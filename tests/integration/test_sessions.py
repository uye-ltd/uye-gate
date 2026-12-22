import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Final

import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import PostgresOrmSettings
from app.infra.crypto import Cipher
from app.infra.storage.postgres_orm import create_handle
from app.infra.storage.sessions import PostgresSessionStore
from app.services.errors import IdentityUnavailableError, SessionsUnavailableError
from app.services.login import Identity, LogoutNotice, TokenSet
from app.services.sessions import NewSession, Sessions, digest
from tests.conftest import make_site
from tests.services.test_sessions import Clock, FakeProvider

pytestmark = pytest.mark.enable_socket

OLD: Final[str] = "ab" * 32
NEW: Final[str] = "cd" * 32
SITE = make_site()
NOW: Final[datetime] = datetime.now(UTC).replace(microsecond=0)

type Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def factory(postgres_dsn: str) -> AsyncIterator[Factory]:
    """Provide an empty session table."""
    engine = create_async_engine(postgres_dsn, pool_size=5, max_overflow=5)
    result: Factory = async_sessionmaker(engine, expire_on_commit=False)
    async with result.begin() as database:
        await database.execute(text("DELETE FROM sessions"))
    yield result
    await engine.dispose()


def tokens(number: int, lifetime: timedelta = timedelta(days=30)) -> TokenSet:
    """Build recognizable tokens."""
    return TokenSet(
        f"access-{number}", f"refresh-{number}", NOW + timedelta(minutes=5), NOW + lifetime
    )


def session(name: str, keycloak_session: str = "session-1", site: str = "lexikon") -> NewSession:
    """Build a session of one user."""
    identity = Identity("user-1", keycloak_session)
    return NewSession(digest(name), site, identity, tokens(1), NOW, NOW + timedelta(days=30))


async def rows(factory: Factory) -> int:
    """Count the stored sessions."""
    async with factory() as database:
        return int(await database.scalar(text("SELECT count(*) FROM sessions")) or 0)


async def test_nothing_readable_is_stored(factory: Factory) -> None:
    store = PostgresSessionStore(factory, Cipher("tokens", NEW))
    await store.add(session("secret-cookie"))

    async with factory() as database:
        stored = str((await database.execute(text("SELECT * FROM sessions"))).one())

    for value in ("secret-cookie", "access-1", "refresh-1"):
        assert value not in stored
    assert await store.tokens(digest("secret-cookie"), "lexikon", NOW) == tokens(1)


async def test_lookups_respect_site_and_expiry(factory: Factory) -> None:
    store = PostgresSessionStore(factory, Cipher("tokens", NEW))
    await store.add(session("a"))
    key, late = digest("a"), NOW + timedelta(days=30)

    assert await store.tokens(key, "press", NOW) is None
    assert await store.tokens(digest("b"), "lexikon", NOW) is None
    assert await store.tokens(key, "lexikon", late) is None
    async with store.lock(key, "lexikon", late) as locked:
        assert locked is None
    assert await store.pop(key, "press") is None
    assert await store.pop(key, "lexikon") == tokens(1)
    assert await store.pop(key, "lexikon") is None


async def test_a_renewal_replaces_tokens_and_can_only_shorten(factory: Factory) -> None:
    store = PostgresSessionStore(factory, Cipher("tokens", NEW))
    await store.add(session("a"))
    key = digest("a")

    async with store.lock(key, "lexikon", NOW) as locked:
        assert locked is not None
        await locked.replace(tokens(2, timedelta(days=90)))
        assert locked.tokens.access_token == "access-2"
    assert await store.tokens(key, "lexikon", NOW + timedelta(days=30)) is None

    async with store.lock(key, "lexikon", NOW) as locked:
        assert locked is not None
        await locked.replace(tokens(3, timedelta(hours=1)))
    assert await store.tokens(key, "lexikon", NOW + timedelta(hours=1)) is None
    assert (await store.tokens(key, "lexikon", NOW)) == tokens(3, timedelta(hours=1))


async def test_a_failed_renewal_changes_nothing(factory: Factory) -> None:
    store = PostgresSessionStore(factory, Cipher("tokens", NEW))
    await store.add(session("a"))

    async def fail() -> None:
        async with store.lock(digest("a"), "lexikon", NOW) as locked:
            assert locked is not None
            await locked.replace(tokens(2))
            raise IdentityUnavailableError

    with pytest.raises(IdentityUnavailableError):
        await fail()

    assert await store.tokens(digest("a"), "lexikon", NOW) == tokens(1)


async def test_notices_and_cleanup(factory: Factory) -> None:
    store = PostgresSessionStore(factory, Cipher("tokens", NEW))
    for name, keycloak_session, site in (
        ("a", "session-1", "lexikon"),
        ("b", "session-2", "lexikon"),
        ("c", "session-3", "lexikon"),
        ("d", "session-1", "press"),
    ):
        await store.add(session(name, keycloak_session, site))

    assert await store.remove("lexikon", LogoutNotice("lexikon", "user-1", "session-1")) == 1
    assert await store.remove("lexikon", LogoutNotice("lexikon", "user-2", None)) == 0
    assert await store.remove("lexikon", LogoutNotice("lexikon", "user-1", None)) == 2
    assert await store.purge(NOW) == 0
    assert await store.purge(NOW + timedelta(days=30)) == 1
    assert await rows(factory) == 0


async def test_keys_can_be_rotated(factory: Factory) -> None:
    before = PostgresSessionStore(factory, Cipher("tokens", OLD))
    during = PostgresSessionStore(factory, Cipher("tokens", NEW, OLD))
    after = PostgresSessionStore(factory, Cipher("tokens", NEW))
    await before.add(session("a"))
    key = digest("a")

    assert await during.tokens(key, "lexikon", NOW) == tokens(1)
    assert await after.tokens(key, "lexikon", NOW) is None
    async with after.lock(key, "lexikon", NOW) as locked:
        assert locked is None
    # The wrong key hides sessions, but does not delete them.
    assert await rows(factory) == 1

    async with during.lock(key, "lexikon", NOW) as locked:
        assert locked is not None
        await locked.replace(tokens(2))
    assert await after.tokens(key, "lexikon", NOW) == tokens(2)


async def test_parallel_processes_refresh_once(factory: Factory) -> None:
    clock = Clock()
    provider = FakeProvider(clock)
    cipher = Cipher("tokens", NEW)
    processes = [
        Sessions(
            provider,
            PostgresSessionStore(factory, cipher),
            timedelta(days=30),
            timedelta(seconds=30),
            clock,
        )
        for _ in range(4)
    ]
    secret = await processes[0].create(SITE, Identity("user-1", "session-1"), provider.tokens())

    for expected in range(1, 6):
        clock.now += timedelta(minutes=10)
        results = await asyncio.gather(
            *(process.access(SITE, secret) for process in processes for _ in range(15))
        )
        assert {result.token for result in results} == {f"access-{expected}"}
        assert provider.refreshes == expected


async def test_a_logout_waits_for_a_renewal_and_ends_its_result(factory: Factory) -> None:
    clock = Clock()
    provider = FakeProvider(clock)
    store = PostgresSessionStore(factory, Cipher("tokens", NEW))
    sessions = Sessions(provider, store, timedelta(days=30), timedelta(seconds=30), clock)
    secret = await sessions.create(SITE, Identity("user-1", "session-1"), provider.tokens())
    clock.now += timedelta(minutes=10)
    provider.gate.clear()

    request = asyncio.create_task(sessions.access(SITE, secret))
    await provider.started.wait()
    logout = asyncio.create_task(sessions.end(SITE, secret))
    await wait_for_lock(factory)
    provider.gate.set()
    await asyncio.gather(request, logout)

    assert provider.logouts == ["refresh-1"]
    assert await rows(factory) == 0


async def wait_for_lock(factory: Factory) -> None:
    """Return once another transaction waits for a row."""
    query = text("SELECT count(*) FROM pg_locks WHERE NOT granted")
    async with asyncio.timeout(5), factory() as database:
        # Only the database knows about the wait, so there is no event to await.
        while not await database.scalar(query):  # noqa: ASYNC110
            await asyncio.sleep(0.01)


async def test_a_database_outage_has_no_details() -> None:
    dsn = SecretStr("postgresql+psycopg://user:hunter2@127.0.0.1:1/none")
    handle = await create_handle(PostgresOrmSettings(dsn=dsn, connect_timeout=1))
    store = PostgresSessionStore(await handle.acquire(), Cipher("tokens", NEW))  # type: ignore[arg-type]

    with pytest.raises(SessionsUnavailableError) as error:
        await store.add(session("a"))

    assert "hunter2" not in str(error.value)
    await handle.close()
