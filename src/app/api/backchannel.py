from typing import Final
from urllib.parse import parse_qs

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.api.dependencies.site import ActiveGate
from app.core.problems import problem_response
from app.services.errors import BodyTooLargeError, InvalidTokenError

MAX_BODY_BYTES: Final[int] = 64 * 1024

NO_STORE: Final[dict[str, str]] = {"Cache-Control": "no-store"}

logger = structlog.get_logger()

# Keycloak calls this inside the container network; infra-edge does not route /internal/.
router = APIRouter(prefix="/internal", tags=["internal"])


async def read_form(request: Request) -> dict[str, list[str]]:
    """Read a small URL-encoded body."""
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise BodyTooLargeError
    return parse_qs(body.decode("latin-1"))


@router.post("/backchannel-logout")
async def backchannel_logout(request: Request, gate: ActiveGate) -> Response:
    """End the sessions named by Keycloak; the token's audience selects the site."""
    tokens = (await read_form(request)).get("logout_token", [])
    try:
        if len(tokens) != 1:
            raise InvalidTokenError
        notice = await gate.provider.read_logout_token(tokens[0])
    except InvalidTokenError as exc:
        logger.warning("logout_token_refused")
        return problem_response(400, detail=str(exc), headers=NO_STORE)

    site = next(site for site in gate.sites.values() if site.client_id == notice.client_id)
    removed = await gate.sessions.end_by_notice(site, notice)
    logger.info("backchannel_logout", site=site.name, sessions=removed)
    return Response(status_code=200, headers=NO_STORE)
