import asyncio
import contextvars
import hashlib
import re
import secrets
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol, final

from app.services.errors import GrantRefusedError, IdentityUnavailableError
from app.services.login import Identity, IdentityProvider, LogoutNotice, TokenSet
from app.services.sites import Site

SECRET_FORMAT: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_-]{43}")

# While Keycloak is down, a token this close to its end would expire on the way to the backend.
LAST_USE: Final[timedelta] = timedelta(seconds=2)


def utc_now() -> datetime:
    """Return the current time."""
    return datetime.now(UTC)


def digest(secret: str) -> bytes:
    """Return the only form of a session ID that is stored."""
    return hashlib.sha256(secret.encode()).digest()


@final
@dataclass(frozen=True, slots=True)
class NewSession:
    """A session to store after a login."""

    key: bytes = field(repr=False)
    site: str
    identity: Identity
    tokens: TokenSet
    created_at: datetime
    expires_at: datetime


class LockedSession(Protocol):
    """A stored session whose row is locked until the transaction ends."""

    @property
    def tokens(self) -> TokenSet:
        """Return the tokens as they are now, after any earlier renewal."""
        ...

    async def replace(self, tokens: TokenSet) -> None:
        """Store renewed tokens and shorten the session if Keycloak's ends earlier."""
        ...

    async def delete(self) -> None:
        """Remove the session."""
        ...


class SessionStore(Protocol):
    """Persist sessions; every method is one transaction."""

    async def add(self, session: NewSession) -> None:
        """Store a session."""
        ...

    async def tokens(self, key: bytes, site: str, now: datetime) -> TokenSet | None:
        """Return the tokens of a live session without locking it."""
        ...

    def lock(
        self, key: bytes, site: str, now: datetime
    ) -> AbstractAsyncContextManager[LockedSession | None]:
        """Lock a live session, and commit on exit."""
        ...

    async def pop(self, key: bytes, site: str) -> TokenSet | None:
        """Remove a session and return its last tokens."""
        ...

    async def remove(self, site: str, notice: LogoutNotice) -> int:
        """Remove the sessions that a logout notice names."""
        ...

    async def purge(self, now: datetime) -> int:
        """Remove expired sessions."""
        ...


@final
@dataclass(frozen=True, slots=True)
class Access:
    """What a session cookie is worth: a token, or nothing because the session is over."""

    token: str | None = field(repr=False)


@final
class Sessions:
    """Create, renew and end browser sessions."""

    def __init__(
        self,
        provider: IdentityProvider,
        store: SessionStore,
        lifetime: timedelta,
        leeway: timedelta,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._provider = provider
        self._store = store
        self.lifetime = lifetime
        self._leeway = leeway
        self._clock = clock
        self._renewals: dict[bytes, asyncio.Task[TokenSet | None]] = {}

    async def create(self, site: Site, identity: Identity, tokens: TokenSet) -> str:
        """Store a new session and return the secret for the cookie."""
        secret = secrets.token_urlsafe(32)
        now = self._clock()
        expires_at = min(now + self.lifetime, tokens.refresh_expires_at)
        await self._store.add(
            NewSession(digest(secret), site.name, identity, tokens, now, expires_at)
        )
        return secret

    async def access(self, site: Site, secret: str) -> Access:
        """Return a valid access token, renewing it first when it is about to expire."""
        if SECRET_FORMAT.fullmatch(secret) is None:
            return Access(None)
        key = digest(secret)
        tokens = await self._store.tokens(key, site.name, self._clock())
        if tokens is None or self._fresh(tokens):
            return Access(tokens and tokens.access_token)

        try:
            renewed = await self._renew_once(site, key)
        except IdentityUnavailableError:
            if tokens.expires_at > self._clock() + LAST_USE:
                return Access(tokens.access_token)
            raise
        return Access(renewed and renewed.access_token)

    async def forget(self, site: Site, secret: str) -> TokenSet | None:
        """Remove a session here only; Keycloak's own session stays."""
        if SECRET_FORMAT.fullmatch(secret) is None:
            return None
        return await self._store.pop(digest(secret), site.name)

    async def end(self, site: Site, secret: str) -> None:
        """Log out: remove the session here, then end it in Keycloak if Keycloak responds."""
        tokens = await self.forget(site, secret)
        if tokens is None:
            return
        try:
            await self._provider.end_session(site, tokens.refresh_token)
        except IdentityUnavailableError, GrantRefusedError:
            # The provider has logged the reason; the session is gone here either way.
            return

    async def end_by_notice(self, site: Site, notice: LogoutNotice) -> int:
        """Remove the sessions that Keycloak reports as ended."""
        return await self._store.remove(site.name, notice)

    async def purge(self) -> int:
        """Remove expired sessions."""
        return await self._store.purge(self._clock())

    async def close(self) -> None:
        """Wait for running renewals: Keycloak may have replaced their tokens already."""
        await asyncio.gather(*self._renewals.values(), return_exceptions=True)

    def _fresh(self, tokens: TokenSet) -> bool:
        return tokens.expires_at > self._clock() + self._leeway

    async def _renew_once(self, site: Site, key: bytes) -> TokenSet | None:
        """Share one renewal between parallel requests, and finish it when they disconnect."""
        task = self._renewals.get(key)
        if task is None:
            # A fresh context keeps the first request's ID out of the task's logs.
            task = asyncio.create_task(self._renew(site, key), context=contextvars.Context())
            self._renewals[key] = task
            task.add_done_callback(lambda done: self._finished(key, done))
        return await asyncio.shield(task)

    def _finished(self, key: bytes, task: asyncio.Task[TokenSet | None]) -> None:
        del self._renewals[key]
        # Without waiting requests nobody else reads the exception, and asyncio would log it.
        if not task.cancelled():
            task.exception()

    async def _renew(self, site: Site, key: bytes) -> TokenSet | None:
        # The row lock covers what the task cannot: another process, for example during a deploy.
        async with self._store.lock(key, site.name, self._clock()) as session:
            if session is None:
                return None
            if self._fresh(session.tokens):
                return session.tokens
            try:
                tokens = await self._provider.refresh(site, session.tokens.refresh_token)
            except GrantRefusedError:
                await session.delete()
                return None
            await session.replace(tokens)
            return tokens
