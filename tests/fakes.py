import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from unittest.mock import AsyncMock

from app.infra.storage.base import StorageHandle
from app.services.errors import SessionsUnavailableError
from app.services.login import LogoutNotice, TokenSet
from app.services.sessions import LockedSession, NewSession


def make_handle(
    client: object,
    check: Callable[[], Awaitable[None]] | None = None,
    close: Callable[[], Awaitable[None]] | None = None,
) -> StorageHandle:
    """Wrap a fake client in a handle whose lifecycle calls are mocks by default."""
    return StorageHandle.of(client, check=check or AsyncMock(), close=close or AsyncMock())


class FakeLockedSession:
    """Change one row of a `FakeStore`."""

    def __init__(self, store: FakeStore, key: bytes) -> None:
        self._store = store
        self._key = key

    @property
    def tokens(self) -> TokenSet:
        return self._store.rows[self._key].tokens

    async def replace(self, tokens: TokenSet) -> None:
        row = self._store.rows[self._key]
        self._store.rows[self._key] = replace(
            row, tokens=tokens, expires_at=min(row.expires_at, tokens.refresh_expires_at)
        )

    async def delete(self) -> None:
        del self._store.rows[self._key]


class FakeStore:
    """Mirror `PostgresSessionStore` in memory, with one lock instead of row locks."""

    def __init__(self) -> None:
        self.rows: dict[bytes, NewSession] = {}
        self.down = False
        self._lock = asyncio.Lock()

    def _live(self, key: bytes, site: str, now: datetime) -> NewSession | None:
        if self.down:
            raise SessionsUnavailableError
        row = self.rows.get(key)
        return row if row is not None and row.site == site and row.expires_at > now else None

    async def add(self, session: NewSession) -> None:
        if self.down:
            raise SessionsUnavailableError
        self.rows[session.key] = session

    async def tokens(self, key: bytes, site: str, now: datetime) -> TokenSet | None:
        row = self._live(key, site, now)
        return None if row is None else row.tokens

    @asynccontextmanager
    async def lock(
        self, key: bytes, site: str, now: datetime
    ) -> AsyncIterator[LockedSession | None]:
        async with self._lock:
            yield None if self._live(key, site, now) is None else FakeLockedSession(self, key)

    async def pop(self, key: bytes, site: str) -> TokenSet | None:
        async with self._lock:
            if self.down:
                raise SessionsUnavailableError
            if key not in self.rows or self.rows[key].site != site:
                return None
            return self.rows.pop(key).tokens

    async def remove(self, site: str, notice: LogoutNotice) -> int:
        def named(row: NewSession) -> bool:
            if notice.session_id is not None:
                return row.identity.session_id == notice.session_id
            return row.identity.subject == notice.subject

        return self._drop([k for k, row in self.rows.items() if row.site == site and named(row)])

    async def purge(self, now: datetime) -> int:
        return self._drop([key for key, row in self.rows.items() if row.expires_at <= now])

    def _drop(self, keys: list[bytes]) -> int:
        if self.down:
            raise SessionsUnavailableError
        for key in keys:
            del self.rows[key]
        return len(keys)
