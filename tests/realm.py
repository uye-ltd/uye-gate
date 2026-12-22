import base64
import hashlib
import secrets
import time
from dataclasses import dataclass, field
from functools import cache
from typing import Any, Final
from urllib.parse import parse_qs, parse_qsl, urlsplit

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, generate_private_key

ISSUER: Final[str] = "https://auth.example.test/realms/uye"
INTERNAL: Final[str] = "http://keycloak:8080/realms/uye"
LOGOUT_EVENT: Final[str] = "http://schemas.openid.net/event/backchannel-logout"


@cache
def signing_key(name: str) -> RSAPrivateKey:
    """Create each named key once: RSA keys are slow to generate."""
    return generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class Grant:
    """A login code that the realm has issued."""

    client_id: str
    redirect_uri: str
    challenge: str
    nonce: str


@dataclass
class FakeRealm:
    """A Keycloak realm behind an HTTP transport, with refresh token rotation."""

    secrets: dict[str, str]
    key_id: str = "key-1"
    down: bool = False
    status: int | None = None
    access_lifespan: int = 300
    session_lifespan: int = 30 * 86400
    codes: dict[str, Grant] = field(default_factory=dict)
    refresh_tokens: dict[str, str] = field(default_factory=dict)
    ended: set[str] = field(default_factory=set)
    requests: list[str] = field(default_factory=list)
    id_claims: dict[str, Any] = field(default_factory=dict)
    issued: int = 0

    def sign(self, claims: dict[str, Any], key: str | None = None, **headers: object) -> str:
        """Sign claims as the realm, or with another key under the realm's key ID."""
        return jwt.encode(
            {k: v for k, v in claims.items() if v is not None},
            signing_key(key or self.key_id),
            algorithm="RS256",
            headers={"kid": self.key_id, **headers},
        )

    def authorize(self, location: str) -> dict[str, str]:
        """Log a user in at a login page address and return the callback parameters."""
        assert location.startswith(f"{ISSUER}/protocol/openid-connect/auth?")
        query = dict(parse_qsl(urlsplit(location).query))
        assert query["response_type"] == "code"
        assert query["code_challenge_method"] == "S256"
        code = secrets.token_urlsafe(16)
        self.codes[code] = Grant(
            query["client_id"], query["redirect_uri"], query["code_challenge"], query["nonce"]
        )
        return {"code": code, "state": query["state"], "iss": ISSUER}

    def logout_token(self, **changes: object) -> str:
        """Create a back-channel logout token; None removes a claim."""
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": "lexikon",
            "iat": now,
            "exp": now + 120,
            "jti": secrets.token_urlsafe(8),
            "events": {LOGOUT_EVENT: {}},
            "sub": "user-1",
            "sid": "session-1",
        }
        return self.sign({**claims, **changes}, typ="logout+jwt")

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Answer like the realm's internal endpoints."""
        endpoint = str(request.url).removeprefix(f"{INTERNAL}/protocol/openid-connect/")
        self.requests.append(endpoint)
        if self.down:
            raise httpx2.ConnectError("connection refused")
        if self.status is not None:
            return httpx2.Response(self.status, text="broken")
        if endpoint == "certs":
            return self.certificates()

        body = (await request.aread()).decode()
        form = {name: values[0] for name, values in parse_qs(body).items()}
        if self.secrets.get(form["client_id"]) != form["client_secret"]:
            return httpx2.Response(401, json={"error": "unauthorized_client"})
        return self.logout(form["refresh_token"]) if endpoint == "logout" else self.grant(form)

    def certificates(self) -> httpx2.Response:
        """Publish the current signing key."""
        key = jwt.algorithms.RSAAlgorithm.to_jwk(
            signing_key(self.key_id).public_key(), as_dict=True
        )
        published = {**key, "kid": self.key_id, "alg": "RS256", "use": "sig"}
        return httpx2.Response(200, json={"keys": [published]})

    def logout(self, token: str) -> httpx2.Response:
        """End the session of a refresh token."""
        session = self.refresh_tokens.pop(token, None)
        if session is None:
            return self.refuse()
        self.ended.add(session)
        return httpx2.Response(204)

    def grant(self, form: dict[str, str]) -> httpx2.Response:
        """Answer a token request."""
        if form["grant_type"] == "refresh_token":
            return self.renew(form["refresh_token"])
        return self.redeem(form)

    @staticmethod
    def refuse() -> httpx2.Response:
        """Refuse a code or a refresh token."""
        body = {"error": "invalid_grant", "error_description": "details of the user"}
        return httpx2.Response(400, json=body)

    def renew(self, token: str) -> httpx2.Response:
        """Rotate a refresh token; a second use of the same one ends the session."""
        session = self.refresh_tokens.pop(token, None)
        if session is None or session in self.ended:
            self.ended.add("session-1")
            return self.refuse()
        return httpx2.Response(200, json=self.tokens(session))

    def redeem(self, form: dict[str, str]) -> httpx2.Response:
        """Exchange a code once, checking the client, the address and PKCE."""
        grant = self.codes.pop(form["code"], None)
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        if grant is None or (grant.client_id, grant.redirect_uri, grant.challenge) != (
            form["client_id"],
            form["redirect_uri"],
            challenge,
        ):
            return self.refuse()
        answer = self.tokens("session-1")
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": grant.client_id,
            "azp": grant.client_id,
            "iat": now,
            "exp": now + 300,
            "sub": "user-1",
            "sid": "session-1",
            "nonce": grant.nonce,
            **self.id_claims,
        }
        return httpx2.Response(200, json={**answer, "id_token": self.sign(claims)})

    def tokens(self, session: str) -> dict[str, object]:
        """Issue the next pair of tokens for a session."""
        self.issued += 1
        refresh_token = f"refresh-{self.issued}"
        self.refresh_tokens[refresh_token] = session
        return {
            "access_token": f"access-{self.issued}",
            "refresh_token": refresh_token,
            "expires_in": self.access_lifespan,
            "refresh_expires_in": self.session_lifespan,
        }
