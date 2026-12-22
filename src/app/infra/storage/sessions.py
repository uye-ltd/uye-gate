import json
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime
from typing import Final, final

import structlog
from sqlalchemy import (
    ColumnElement,
    DateTime,
    Index,
    LargeBinary,
    String,
    Text,
    delete,
    func,
    select,
    text,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from app.core.metrics import observe_database_operation
from app.infra.crypto import Cipher, DecryptionError
from app.infra.storage.models import Base
from app.services.errors import SessionsUnavailableError
from app.services.login import LogoutNotice, TokenSet
from app.services.sessions import LockedSession, NewSession

logger = structlog.get_logger()

# Longer than one request to Keycloak, which another process may be waiting for.
LOCK_TIMEOUT: Final[str] = "SET LOCAL lock_timeout = '10s'"


class SessionRow(Base):
    """Map browser sessions; neither the cookie value nor the tokens are readable here."""

    __tablename__ = "sessions"
    __table_args__ = (
        Index("ix_sessions_site_keycloak_session", "site", "keycloak_session"),
        Index("ix_sessions_site_subject", "site", "subject"),
        Index("ix_sessions_expires_at", "expires_at"),
    )

    key: Mapped[bytes] = mapped_column(LargeBinary(32), primary_key=True)
    site: Mapped[str] = mapped_column(String(64))
    subject: Mapped[str] = mapped_column(String(255))
    keycloak_session: Mapped[str] = mapped_column(String(255))
    tokens: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def observe(operation: str) -> AbstractAsyncContextManager[None]:
    """Measure one session operation."""
    return observe_database_operation("postgres_orm", operation)


def seal(tokens: TokenSet, cipher: Cipher) -> str:
    """Encrypt tokens for storage."""
    return cipher.encrypt(
        json.dumps(
            {
                "access": tokens.access_token,
                "refresh": tokens.refresh_token,
                "expires": tokens.expires_at.isoformat(),
                "refresh_expires": tokens.refresh_expires_at.isoformat(),
            }
        )
    )


def unseal(value: str, cipher: Cipher) -> TokenSet | None:
    """Decrypt stored tokens; a session encrypted with a lost key counts as absent."""
    try:
        data = json.loads(cipher.decrypt(value))
    except DecryptionError:
        logger.error("session_undecryptable")
        return None
    return TokenSet(
        access_token=data["access"],
        refresh_token=data["refresh"],
        expires_at=datetime.fromisoformat(data["expires"]),
        refresh_expires_at=datetime.fromisoformat(data["refresh_expires"]),
    )


@final
class PostgresLockedSession:
    """Change one locked row inside the active transaction."""

    def __init__(
        self, database: AsyncSession, row: SessionRow, tokens: TokenSet, cipher: Cipher
    ) -> None:
        self._database = database
        self._row = row
        self._cipher = cipher
        self.tokens = tokens

    async def replace(self, tokens: TokenSet) -> None:
        """Store renewed tokens and shorten the session if Keycloak's ends earlier."""
        self._row.tokens = seal(tokens, self._cipher)
        self._row.expires_at = min(self._row.expires_at, tokens.refresh_expires_at)
        self.tokens = tokens

    async def delete(self) -> None:
        """Remove the session."""
        await self._database.delete(self._row)


@final
class PostgresSessionStore:
    """Persist sessions in PostgreSQL."""

    def __init__(self, factory: async_sessionmaker[AsyncSession], cipher: Cipher) -> None:
        self._factory = factory
        self._cipher = cipher

    async def add(self, session: NewSession) -> None:
        """Store a session."""
        async with observe("sessions.add"), self._transaction("sessions.add") as database:
            database.add(
                SessionRow(
                    key=session.key,
                    site=session.site,
                    subject=session.identity.subject,
                    keycloak_session=session.identity.session_id,
                    tokens=seal(session.tokens, self._cipher),
                    created_at=session.created_at,
                    expires_at=session.expires_at,
                )
            )

    async def tokens(self, key: bytes, site: str, now: datetime) -> TokenSet | None:
        """Return the tokens of a live session without locking it."""
        query = select(SessionRow.tokens).where(
            SessionRow.key == key, SessionRow.site == site, SessionRow.expires_at > now
        )
        async with observe("sessions.get"), self._transaction("sessions.get") as database:
            value = await database.scalar(query)
        return None if value is None else unseal(value, self._cipher)

    @asynccontextmanager
    async def lock(
        self, key: bytes, site: str, now: datetime
    ) -> AsyncIterator[LockedSession | None]:
        """Lock a live session, and commit on exit."""
        query = (
            select(SessionRow)
            .where(SessionRow.key == key, SessionRow.site == site, SessionRow.expires_at > now)
            .with_for_update()
        )
        # Not measured as a database operation: it lasts as long as the request to Keycloak.
        async with self._transaction("sessions.renew", locks=True) as database:
            row = await database.scalar(query)
            tokens = None if row is None else unseal(row.tokens, self._cipher)
            if row is None or tokens is None:
                yield None
            else:
                yield PostgresLockedSession(database, row, tokens, self._cipher)

    async def pop(self, key: bytes, site: str) -> TokenSet | None:
        """Remove a session and return its last tokens."""
        query = (
            delete(SessionRow)
            .where(SessionRow.key == key, SessionRow.site == site)
            .returning(SessionRow.tokens)
        )
        async with (
            observe("sessions.pop"),
            self._transaction("sessions.pop", locks=True) as database,
        ):
            value = await database.scalar(query)
        return None if value is None else unseal(value, self._cipher)

    async def remove(self, site: str, notice: LogoutNotice) -> int:
        """Remove the sessions that a logout notice names."""
        owner = (
            SessionRow.keycloak_session == notice.session_id
            if notice.session_id is not None
            else SessionRow.subject == notice.subject
        )
        return await self._delete("sessions.remove", SessionRow.site == site, owner)

    async def purge(self, now: datetime) -> int:
        """Remove expired sessions."""
        return await self._delete("sessions.purge", SessionRow.expires_at <= now)

    async def _delete(self, operation: str, *conditions: ColumnElement[bool]) -> int:
        removed = delete(SessionRow).where(*conditions).returning(SessionRow.key).cte("removed")
        async with observe(operation), self._transaction(operation, locks=True) as database:
            count = await database.scalar(select(func.count()).select_from(removed))
        return count or 0

    @asynccontextmanager
    async def _transaction(
        self, operation: str, *, locks: bool = False
    ) -> AsyncIterator[AsyncSession]:
        """Run one transaction; database failures become a service error without details."""
        try:
            async with self._factory.begin() as database:
                if locks:
                    await database.execute(text(LOCK_TIMEOUT))
                yield database
        except SQLAlchemyError as exc:
            logger.warning("database_failed", operation=operation, reason=type(exc).__name__)
            raise SessionsUnavailableError from exc
