import re
from collections.abc import AsyncIterator, Iterable, Iterator
from typing import Final, final, override

import httpx2
import structlog
from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse
from opentelemetry import propagate
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from app.api.cookies import GATE_COOKIES, SESSION_COOKIE, clear_cookie
from app.api.dependencies.site import ActiveGate, CurrentSite
from app.infra.upstream import UpstreamRequest
from app.services.browser import require_same_origin
from app.services.errors import BodyTooLargeError, InvalidRequestError
from app.services.sites import Site

type Header = tuple[bytes, bytes]

# Meaningful for one connection only (RFC 9110, section 7.6.1).
HOP_BY_HOP: Final[frozenset[str]] = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authentication-info",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)

# Headers that backends or their frameworks may trust: identity, client address, original URL.
UNTRUSTED: Final[re.Pattern[str]] = re.compile(
    r"authorization|cookie|host|expect|forwarded|via|x-request-id"
    r"|(x-)?(remote|real|client|cluster-client|true-client|forwarded|original|envoy|proxy)-.*"
    r"|x-(auth|authenticated|authenticate|user|username|email|groups|roles)(-.*)?"
    r"|(cf|fastly|true)-(connecting|client)-ip"
    r"|x-(rewrite-url|host|http-method|http-method-override|method-override)"
)

FORBIDDEN_PATH: Final[re.Pattern[str]] = re.compile(r"[\\\x00-\x1f\x7f]|(^|/)\.{1,2}(/|$)")

METHODS: Final[list[str]] = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

router = APIRouter(tags=["proxy"])


@final
class ProxiedResponse(StreamingResponse):
    """Stream a backend response unchanged and always release its connection."""

    def __init__(self, upstream: httpx2.Response) -> None:
        super().__init__(upstream.aiter_raw(), upstream.status_code)
        self._upstream = upstream
        self.raw_headers = list(without_hop_by_hop(upstream.headers.raw))

    @override
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the response; a client that leaves early also ends the backend request."""
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._upstream.aclose()


def header_name(raw: bytes) -> str:
    """Normalize a header name; some servers treat `_` as `-`."""
    return raw.decode("latin-1").lower().replace("_", "-")


def without_hop_by_hop(headers: Iterable[Header]) -> Iterator[Header]:
    """Drop headers of this connection, including those that `Connection` names."""
    headers = list(headers)
    named = {
        header_name(option.strip())
        for name, value in headers
        if header_name(name) == "connection"
        for option in value.split(b",")
    }
    for name, value in headers:
        if header_name(name) not in HOP_BY_HOP | named:
            yield name.lower(), value


def without_gate_cookies(value: str) -> str:
    """Remove the gate's cookies and keep those of the backend."""
    pairs = (pair.strip() for pair in value.split(";"))
    return "; ".join(p for p in pairs if p and p.split("=", 1)[0].strip() not in GATE_COOKIES)


def request_headers(request: Request, site: Site, token: str | None) -> list[Header]:
    """Build the headers for the backend: the gate alone states identity and origin."""
    headers = [
        (name, value)
        for name, value in without_hop_by_hop(request.headers.raw)
        if UNTRUSTED.fullmatch(header_name(name)) is None
    ]
    # HTTP/2 clients may split the cookies into several headers.
    cookies = without_gate_cookies("; ".join(request.headers.getlist("cookie")))
    own = {
        "host": site.host,
        "x-forwarded-host": site.host,
        "x-forwarded-proto": "https",
        "x-forwarded-for": request.client.host if request.client is not None else "",
        "x-request-id": structlog.contextvars.get_contextvars()["request_id"],
        "cookie": cookies,
        "authorization": f"Bearer {token}" if token is not None else "",
    }
    headers += [(name.encode(), value.encode("latin-1")) for name, value in own.items() if value]

    trace: dict[str, str] = {}
    propagate.inject(trace)
    if trace:
        headers = [header for header in headers if header[0].decode("latin-1") not in trace]
        headers += [(name.encode(), value.encode()) for name, value in trace.items()]
    return headers


def request_target(request: Request) -> bytes:
    """Return the path and query exactly as received, unless the path leaves `/api/`."""
    if FORBIDDEN_PATH.search(request.scope["path"]):
        raise InvalidRequestError
    query: bytes = request.scope["query_string"]
    path: bytes = request.scope["raw_path"]
    return path + (b"?" + query if query else b"")


def request_body(request: Request, limit: int) -> AsyncIterator[bytes] | None:
    """Return the body as a stream that stops at the limit, or None without a body."""
    length = request.headers.get("content-length")
    if length is None and "transfer-encoding" not in request.headers:
        return None
    if length is not None and int(length) > limit:
        raise BodyTooLargeError

    async def stream() -> AsyncIterator[bytes]:
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > limit:
                raise BodyTooLargeError
            if chunk:
                yield chunk

    return stream()


@router.api_route("/api/{path:path}", methods=METHODS, include_in_schema=False)
async def proxy(request: Request, gate: ActiveGate, site: CurrentSite) -> Response:
    """Forward a request to the backend of the site, with the user's token if there is one."""
    require_same_origin(
        request.method,
        request.headers.get("origin"),
        request.headers.get("sec-fetch-site"),
        site.origin,
    )
    target = request_target(request)
    body = request_body(request, site.max_body_bytes)

    secret = request.cookies.get(SESSION_COOKIE)
    token = None if secret is None else (await gate.sessions.access(site, secret)).token
    outgoing = UpstreamRequest(request.method, target, request_headers(request, site, token), body)
    try:
        response: Response = ProxiedResponse(await gate.upstream.send(site, outgoing))
    except ClientDisconnect:
        # Nobody is left to read this.
        return Response(status_code=400)

    if secret is not None and token is None:
        clear_cookie(response, SESSION_COOKIE)
    return response
