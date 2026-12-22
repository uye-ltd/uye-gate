from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Final, final

import httpx2
import structlog

from app.core.metrics import UPSTREAM_FAILURES
from app.services.errors import BackendTimeoutError, BackendUnavailableError
from app.services.sites import Site

logger = structlog.get_logger()

type RawHeaders = Sequence[tuple[bytes, bytes]]

CONNECT_TIMEOUT: Final[float] = 5.0

# Below Uvicorn's own five seconds, so the backend never closes a connection being reused.
KEEPALIVE_EXPIRY: Final[float] = 3.0
MAX_CONNECTIONS: Final[int] = 200


@final
@dataclass(frozen=True, slots=True)
class UpstreamRequest:
    """A request for a backend, with its body still arriving from the client."""

    method: str
    target: bytes
    headers: RawHeaders
    body: AsyncIterator[bytes] | None


def create_transport() -> httpx2.AsyncHTTPTransport:
    """Create the shared connection pool for all backends."""
    limits = httpx2.Limits(
        max_connections=MAX_CONNECTIONS,
        max_keepalive_connections=20,
        keepalive_expiry=KEEPALIVE_EXPIRY,
    )
    return httpx2.AsyncHTTPTransport(limits=limits, retries=1, trust_env=False)


@final
class Upstream:
    """Forward requests to backends.

    It uses the transport directly: a client would store cookies and send them for other users.
    """

    def __init__(self, transport: httpx2.AsyncBaseTransport) -> None:
        self._transport = transport

    async def send(self, site: Site, request: UpstreamRequest) -> httpx2.Response:
        """Return the response with its body unread; the caller closes it."""
        silence = site.response_timeout
        timeout = httpx2.Timeout(silence, connect=CONNECT_TIMEOUT, pool=CONNECT_TIMEOUT)
        outgoing = httpx2.Request(
            request.method,
            httpx2.URL(site.upstream).copy_with(raw_path=request.target),
            headers=list(request.headers),
            content=request.body,
            extensions={"timeout": timeout.as_dict()},
        )
        try:
            return await self._transport.handle_async_request(outgoing)
        except httpx2.ConnectTimeout as exc:
            raise self._failed(site, exc, BackendUnavailableError()) from exc
        except httpx2.TimeoutException as exc:
            raise self._failed(site, exc, BackendTimeoutError()) from exc
        except httpx2.TransportError as exc:
            raise self._failed(site, exc, BackendUnavailableError()) from exc

    async def close(self) -> None:
        """Close all connections."""
        await self._transport.aclose()

    @staticmethod
    def _failed[E: Exception](site: Site, cause: Exception, error: E) -> E:
        reason = type(cause).__name__
        UPSTREAM_FAILURES.labels(site=site.name, reason=reason).inc()
        logger.warning("backend_request_failed", site=site.name, reason=reason)
        return error
