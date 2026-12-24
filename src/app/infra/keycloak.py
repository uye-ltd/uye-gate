import asyncio
import base64
import hashlib
import secrets
import time
from collections.abc import Collection, Mapping
from datetime import UTC, datetime, timedelta
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any, Final, final
from urllib.parse import urlencode

import httpx2
import jwt
import structlog

from app.config import KeycloakSettings
from app.core.metrics import KEYCLOAK_REQUESTS
from app.services.errors import (
    GrantRefusedError,
    IdentityUnavailableError,
    InsufficientLevelError,
    InvalidTokenError,
)
from app.services.login import Identity, LoginAttempt, LogoutNotice, Prompt, TokenSet
from app.services.sites import Site

logger = structlog.get_logger()

ALGORITHMS: Final[tuple[str, ...]] = ("RS256",)
LOGOUT_EVENT: Final[str] = "http://schemas.openid.net/event/backchannel-logout"
CLOCK_SKEW: Final[int] = 30

# A logout token is delivered at once; an old one is a replay.
LOGOUT_TOKEN_AGE: Final[timedelta] = timedelta(minutes=2)

KEYS_MAX_AGE: Final[float] = 600.0

# Tokens with an invented key ID must not cause one request to Keycloak each.
KEYS_MIN_AGE: Final[float] = 10.0


def create_client(timeout: float) -> httpx2.AsyncClient:
    """Create a client that shares no cookies between users and ignores proxy variables."""
    jar = CookieJar(DefaultCookiePolicy(allowed_domains=[]))
    return httpx2.AsyncClient(timeout=timeout, cookies=jar, trust_env=False)


def code_challenge(verifier: str) -> str:
    """Return the S256 challenge of a PKCE verifier."""
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )


def audiences(claims: Mapping[str, Any]) -> list[str]:
    """Return the audience claim as a list."""
    value = claims.get("aud")
    return value if isinstance(value, list) else [value] if isinstance(value, str) else []


def text_or_none(value: object) -> str | None:
    """Return a non-empty string claim."""
    return value if isinstance(value, str) and value else None


@final
class SigningKeys:
    """Cache the realm's public keys, and fetch them again for an unknown key ID."""

    def __init__(self, client: httpx2.AsyncClient, url: str) -> None:
        self._client = client
        self._url = url
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = float("-inf")
        self._lock = asyncio.Lock()

    async def get(self, key_id: str) -> jwt.PyJWK:
        """Return a signing key, or raise when the realm has no such key."""
        async with self._lock:
            age = time.monotonic() - self._fetched_at
            if age > KEYS_MAX_AGE or (key_id not in self._keys and age > KEYS_MIN_AGE):
                await self._fetch(required=key_id not in self._keys)
        if key_id not in self._keys:
            raise InvalidTokenError
        return self._keys[key_id]

    async def _fetch(self, *, required: bool) -> None:
        try:
            response = await self._client.get(self._url)
            response.raise_for_status()
            keys = jwt.PyJWKSet.from_dict(response.json()).keys
        except (httpx2.HTTPError, ValueError, jwt.PyJWTError) as exc:
            logger.warning("signing_keys_unavailable", reason=type(exc).__name__)
            if required:
                raise IdentityUnavailableError from exc
            return
        self._keys = {key.key_id: key for key in keys if key.key_id}
        self._fetched_at = time.monotonic()


@final
class Keycloak:
    """Talk to one realm: the browser uses its public URL, the gate the internal one."""

    def __init__(
        self,
        settings: KeycloakSettings,
        client: httpx2.AsyncClient,
        client_ids: Collection[str],
    ) -> None:
        self.issuer = settings.issuer
        self._endpoint = f"{settings.internal_url}/protocol/openid-connect"
        self._client = client
        self._client_ids = frozenset(client_ids)
        self._keys = SigningKeys(client, f"{self._endpoint}/certs")

    def authorization_url(
        self, site: Site, attempt: LoginAttempt, prompt: Prompt | None = None
    ) -> str:
        """Return the login page address for an attempt; `create` leads to the registration page."""
        query = {
            "response_type": "code",
            "client_id": site.client_id,
            "redirect_uri": site.redirect_uri,
            "scope": "openid",
            "state": attempt.state,
            "nonce": attempt.nonce,
            "code_challenge": code_challenge(attempt.verifier),
            "code_challenge_method": "S256",
        }
        if site.acr_values is not None:
            query["acr_values"] = site.acr_values
        if prompt is not None:
            query["prompt"] = prompt
        return f"{self.issuer}/protocol/openid-connect/auth?{urlencode(query)}"

    async def exchange(
        self, site: Site, code: str, attempt: LoginAttempt
    ) -> tuple[Identity, TokenSet]:
        """Redeem a login code and validate the ID token."""
        answer = await self._token_request(
            site,
            "exchange",
            grant_type="authorization_code",
            code=code,
            redirect_uri=site.redirect_uri,
            code_verifier=attempt.verifier,
        )
        identity = await self._read_id_token(site, answer, attempt.nonce)
        return identity, self._token_set(answer)

    async def refresh(self, site: Site, refresh_token: str) -> TokenSet:
        """Renew tokens; `GrantRefusedError` means that the Keycloak session is over."""
        answer = await self._token_request(
            site, "refresh", grant_type="refresh_token", refresh_token=refresh_token
        )
        return self._token_set(answer)

    async def end_session(self, site: Site, refresh_token: str) -> None:
        """End the Keycloak session, and with it the sessions of all other sites."""
        await self._post(site, "logout", "logout", {"refresh_token": refresh_token})

    async def read_logout_token(self, token: str) -> LogoutNotice:
        """Validate a back-channel logout token."""
        claims = await self._decode(token, None, ["iss", "aud", "iat", "jti", "events"])
        clients = self._client_ids.intersection(audiences(claims))
        issued_at = datetime.fromtimestamp(claims["iat"], UTC)
        events = claims["events"]
        notice = LogoutNotice(
            client_id=next(iter(clients), ""),
            subject=text_or_none(claims.get("sub")),
            session_id=text_or_none(claims.get("sid")),
        )
        if (
            len(clients) != 1
            or not isinstance(events, dict)
            or not isinstance(events.get(LOGOUT_EVENT), dict)
            or "nonce" in claims
            or datetime.now(UTC) - issued_at > LOGOUT_TOKEN_AGE
            or (notice.subject is None and notice.session_id is None)
        ):
            raise InvalidTokenError
        return notice

    async def _token_request(self, site: Site, operation: str, **data: str) -> dict[str, Any]:
        response = await self._post(site, operation, "token", data)
        try:
            answer = response.json()
        except ValueError as exc:
            raise IdentityUnavailableError from exc
        if not isinstance(answer, dict):
            raise IdentityUnavailableError
        return answer

    async def _post(
        self, site: Site, operation: str, path: str, data: Mapping[str, str]
    ) -> httpx2.Response:
        """Send a request as the site's client; logs never contain its body or answer."""

        def record(result: str) -> None:
            KEYCLOAK_REQUESTS.labels(site=site.name, operation=operation, result=result).inc()

        log = logger.bind(site=site.name, operation=operation)
        credentials = {"client_id": site.client_id, "client_secret": site.client_secret}
        try:
            response = await self._client.post(
                f"{self._endpoint}/{path}", data={**credentials, **data}
            )
        except httpx2.HTTPError as exc:
            record("unavailable")
            log.warning("keycloak_unreachable", reason=type(exc).__name__)
            raise IdentityUnavailableError from exc

        if response.is_success:
            record("ok")
            return response
        if self._error_code(response) == "invalid_grant":
            record("refused")
            log.info("keycloak_refused_grant")
            raise GrantRefusedError

        # A wrong client secret must not end everybody's session, so it counts as an outage.
        record("error")
        log.error("keycloak_error", status=response.status_code, error=self._error_code(response))
        raise IdentityUnavailableError

    @staticmethod
    def _error_code(response: httpx2.Response) -> str | None:
        """Return the OAuth error code; its description can name the user or the session."""
        try:
            body = response.json()
        except ValueError:
            return None
        return text_or_none(body.get("error")) if isinstance(body, dict) else None

    @staticmethod
    def _token_set(answer: Mapping[str, Any]) -> TokenSet:
        now = datetime.now(UTC)
        try:
            return TokenSet(
                access_token=str(answer["access_token"]),
                refresh_token=str(answer["refresh_token"]),
                expires_at=now + timedelta(seconds=int(answer["expires_in"])),
                refresh_expires_at=now + timedelta(seconds=int(answer["refresh_expires_in"])),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise IdentityUnavailableError from exc

    async def _read_id_token(self, site: Site, answer: Mapping[str, Any], nonce: str) -> Identity:
        token = text_or_none(answer.get("id_token"))
        if token is None:
            raise InvalidTokenError
        claims = await self._decode(
            token, site.client_id, ["iss", "aud", "exp", "iat", "sub", "nonce", "sid"]
        )
        if (
            not secrets.compare_digest(str(claims["nonce"]).encode(), nonce.encode())
            or claims.get("azp", site.client_id) != site.client_id
            or not self._hash_matches(claims.get("at_hash"), str(answer.get("access_token")))
        ):
            raise InvalidTokenError
        # The browser can change `acr_values` on its way to Keycloak, and a registration ignores it.
        if site.acr_values is not None and claims.get("acr") not in site.acr_values.split():
            raise InsufficientLevelError
        return Identity(subject=str(claims["sub"]), session_id=str(claims["sid"]))

    @staticmethod
    def _hash_matches(expected: object, access_token: str) -> bool:
        """Check the optional link between the ID token and the access token."""
        if expected is None:
            return True
        half = hashlib.sha256(access_token.encode()).digest()[:16]
        actual = base64.urlsafe_b64encode(half).rstrip(b"=").decode()
        return secrets.compare_digest(str(expected).encode(), actual.encode())

    async def _decode(
        self, token: str, audience: str | None, required: list[str]
    ) -> dict[str, Any]:
        """Verify the signature, issuer, times and, when given, the audience."""
        try:
            key_id = text_or_none(jwt.get_unverified_header(token).get("kid"))
            if key_id is None:
                raise InvalidTokenError
            return jwt.decode(
                token,
                await self._keys.get(key_id),
                algorithms=ALGORITHMS,
                audience=audience,
                issuer=self.issuer,
                leeway=CLOCK_SKEW,
                options={"require": required, "verify_aud": audience is not None},
            )
        except (jwt.PyJWTError, ValueError) as exc:
            raise InvalidTokenError from exc
