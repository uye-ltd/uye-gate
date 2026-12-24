import json
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Literal, Protocol, Self, final

from app.services.sites import Site

type Prompt = Literal["create"]


@final
@dataclass(frozen=True, slots=True)
class TokenSet:
    """Keycloak tokens of one session."""

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: datetime
    refresh_expires_at: datetime


@final
@dataclass(frozen=True, slots=True)
class Identity:
    """The validated subject and Keycloak session of an ID token."""

    subject: str
    session_id: str


@final
@dataclass(frozen=True, slots=True)
class LogoutNotice:
    """A validated back-channel logout token."""

    client_id: str
    subject: str | None
    session_id: str | None


@final
@dataclass(frozen=True, slots=True)
class LoginAttempt:
    """What the callback must match; the browser keeps it in an encrypted cookie."""

    site: str
    state: str = field(repr=False)
    nonce: str = field(repr=False)
    verifier: str = field(repr=False)
    next: str

    @classmethod
    def start(cls, site: Site, next_path: str) -> Self:
        """Create an attempt with fresh random values."""
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        return cls(site.name, state, nonce, verifier, next_path)

    def matches(self, site: Site, state: str | None) -> bool:
        """Check that a callback belongs to this attempt."""
        return self.site == site.name and secrets.compare_digest(
            self.state.encode(), (state or "").encode()
        )

    def dump(self) -> str:
        """Serialize the attempt for the encrypted cookie."""
        return json.dumps(asdict(self))

    @classmethod
    def load(cls, value: str) -> Self:
        """Restore an attempt from a decrypted cookie."""
        return cls(**json.loads(value))


class IdentityProvider(Protocol):
    """Keycloak, as the use cases see it."""

    @property
    def issuer(self) -> str:
        """Return the public realm URL that callbacks and tokens name."""
        ...

    def authorization_url(
        self, site: Site, attempt: LoginAttempt, prompt: Prompt | None = None
    ) -> str:
        """Return the login page address for an attempt; `create` leads to the registration page."""
        ...

    async def exchange(
        self, site: Site, code: str, attempt: LoginAttempt
    ) -> tuple[Identity, TokenSet]:
        """Redeem a login code and validate the ID token."""
        ...

    async def refresh(self, site: Site, refresh_token: str) -> TokenSet:
        """Renew tokens; `GrantRefusedError` means that the Keycloak session is over."""
        ...

    async def end_session(self, site: Site, refresh_token: str) -> None:
        """End the Keycloak session, and with it the sessions of all other sites."""
        ...

    async def read_logout_token(self, token: str) -> LogoutNotice:
        """Validate a back-channel logout token."""
        ...
