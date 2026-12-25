from datetime import timedelta
from typing import Final, Literal

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from app.api.cookies import LOGIN_COOKIE, SESSION_COOKIE, clear_cookie, set_cookie
from app.api.dependencies.site import ActiveGate, CurrentSite
from app.container import Gate
from app.core.metrics import LOGINS
from app.infra.crypto import DecryptionError
from app.services.browser import require_same_origin, safe_next
from app.services.errors import GrantRefusedError, InvalidTokenError, UnavailableError
from app.services.login import LoginAttempt, Prompt
from app.services.sites import Site

type LoginError = Literal["denied", "expired", "failed", "unavailable"]

# Long enough to register, find a mail and set up a second factor.
LOGIN_LIFETIME: Final[timedelta] = timedelta(minutes=30)

NO_STORE: Final[dict[str, str]] = {"Cache-Control": "no-store"}

logger = structlog.get_logger()

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/login")
async def login(request: Request, gate: ActiveGate, site: CurrentSite) -> Response:
    """Send the browser to the login page; `next` is where it returns to."""
    return start(request, gate, site)


@router.get("/register")
async def register(request: Request, gate: ActiveGate, site: CurrentSite) -> Response:
    """Send the browser to the registration page; the rest is a login."""
    return start(request, gate, site, prompt="create")


@router.get("/callback")
async def callback(request: Request, gate: ActiveGate, site: CurrentSite) -> Response:
    """Finish a login: redeem the code, set the session cookie and open `next`."""
    old = request.cookies.get(SESSION_COOKIE)
    attempt = read_attempt(request, gate, site)
    if attempt is None:
        return await without_attempt(gate, site, old)

    error = request.query_params.get("error")
    code = request.query_params.get("code")
    # RFC 9207: a response of another server must not reach this realm's token endpoint.
    foreign = request.query_params.get("iss", gate.provider.issuer) != gate.provider.issuer
    if error is not None or not code or foreign:
        return failed(site, "denied" if error == "access_denied" else "failed")

    try:
        identity, tokens = await gate.provider.exchange(site, code, attempt)
        if old is not None:
            await gate.sessions.forget(site, old)
        secret = await gate.sessions.create(site, identity, tokens)
    except (GrantRefusedError, InvalidTokenError) as exc:
        logger.warning("login_refused", site=site.name, reason=exc.kind)
        return failed(site, "failed")
    except UnavailableError:
        return failed(site, "unavailable")

    LOGINS.labels(site=site.name, result="ok").inc()
    response = RedirectResponse(attempt.next, 303, NO_STORE)
    set_cookie(response, SESSION_COOKIE, secret, gate.sessions.lifetime)
    clear_cookie(response, LOGIN_COOKIE)
    return response


@router.post("/logout", status_code=204)
async def logout(request: Request, gate: ActiveGate, site: CurrentSite) -> Response:
    """End the session here and in Keycloak; repeating it is harmless."""
    headers = request.headers
    require_same_origin(
        request.method, headers.get("origin"), headers.get("sec-fetch-site"), site.origin
    )
    secret = request.cookies.get(SESSION_COOKIE)
    if secret is not None:
        await gate.sessions.end(site, secret)
    response = Response(status_code=204, headers=NO_STORE)
    clear_cookie(response, SESSION_COOKIE)
    return response


def start(request: Request, gate: Gate, site: Site, prompt: Prompt | None = None) -> Response:
    """Begin an attempt and send the browser to Keycloak."""
    attempt = LoginAttempt.start(site, safe_next(request.query_params.get("next")))
    location = gate.provider.authorization_url(site, attempt, prompt)
    response = RedirectResponse(location, 303, NO_STORE)
    set_cookie(response, LOGIN_COOKIE, gate.login_cipher.encrypt(attempt.dump()), LOGIN_LIFETIME)
    return response


def read_attempt(request: Request, gate: Gate, site: Site) -> LoginAttempt | None:
    """Return the attempt this browser started, if the callback belongs to it."""
    try:
        text = gate.login_cipher.decrypt(request.cookies.get(LOGIN_COOKIE, ""), LOGIN_LIFETIME)
    except DecryptionError:
        return None
    attempt = LoginAttempt.load(text)
    return attempt if attempt.matches(site, request.query_params.get("state")) else None


async def without_attempt(gate: Gate, site: Site, secret: str | None) -> Response:
    """Handle a repeated or late callback, for example the second of two open login tabs."""
    try:
        if secret is not None and (await gate.sessions.access(site, secret)).token is not None:
            return RedirectResponse("/", 303, NO_STORE)
    except UnavailableError:
        return failed(site, "unavailable")
    return failed(site, "expired")


def failed(site: Site, error: LoginError) -> Response:
    """Return to the site, which explains the error in its own style."""
    LOGINS.labels(site=site.name, result=error).inc()
    response = RedirectResponse(f"/?login_error={error}", 303, NO_STORE)
    clear_cookie(response, LOGIN_COOKIE)
    return response
