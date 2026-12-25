import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.services.errors import (
    GrantRefusedError,
    IdentityUnavailableError,
    SessionsUnavailableError,
)
from app.services.login import Identity, LoginAttempt, LogoutNotice, Prompt, TokenSet
from app.services.sessions import Sessions, digest
from app.services.sites import Site
from tests.conftest import make_site
from tests.fakes import FakeStore

START = datetime(2030, 1, 1, tzinfo=UTC)
IDENTITY = Identity("user-1", "session-1")


class FakeProvider:
    """Rotate refresh tokens; each one works once."""

    issuer = "https://auth.example.test"

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.valid = "refresh-0"
        self.refreshes = 0
        self.logouts: list[str] = []
        self.error: Exception | None = None
        self.gate = asyncio.Event()
        self.gate.set()
        self.started = asyncio.Event()

    def tokens(self) -> TokenSet:
        now = self.clock.now
        month = timedelta(days=30)
        return TokenSet(
            f"access-{self.refreshes}", self.valid, now + timedelta(minutes=5), now + month
        )

    async def refresh(self, site: Site, refresh_token: str) -> TokenSet:
        self.started.set()
        await self.gate.wait()
        if self.error is not None:
            raise self.error
        if refresh_token != self.valid:
            raise GrantRefusedError
        self.refreshes += 1
        self.valid = f"refresh-{self.refreshes}"
        return self.tokens()

    async def end_session(self, site: Site, refresh_token: str) -> None:
        self.logouts.append(refresh_token)
        if self.error is not None:
            raise self.error

    def authorization_url(
        self, site: Site, attempt: LoginAttempt, prompt: Prompt | None = None
    ) -> str:
        raise NotImplementedError

    async def exchange(
        self, site: Site, code: str, attempt: LoginAttempt
    ) -> tuple[Identity, TokenSet]:
        raise NotImplementedError

    async def read_logout_token(self, token: str) -> LogoutNotice:
        raise NotImplementedError


class Clock:
    """A clock that tests move by hand."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


class World:
    """One gate process with its provider, store and clock."""

    def __init__(self) -> None:
        self.clock = Clock()
        self.provider = FakeProvider(self.clock)
        self.store = FakeStore()
        self.site = make_site()
        self.sessions = self.process()

    def process(self) -> Sessions:
        """Start another gate process on the same database."""
        return Sessions(
            self.provider, self.store, timedelta(days=30), timedelta(seconds=30), self.clock
        )

    async def login(self) -> str:
        return await self.sessions.create(self.site, IDENTITY, self.provider.tokens())

    async def token(self, secret: str) -> str | None:
        return (await self.sessions.access(self.site, secret)).token


@pytest.fixture
def world() -> World:
    return World()


async def test_a_session_yields_its_token_until_it_is_about_to_expire(world: World) -> None:
    secret = await world.login()

    assert await world.token(secret) == "access-0"
    world.clock.now += timedelta(minutes=4, seconds=29)
    assert await world.token(secret) == "access-0"
    world.clock.now += timedelta(seconds=1)
    assert await world.token(secret) == "access-1"
    assert world.provider.refreshes == 1


async def test_the_store_knows_only_the_hash(world: World) -> None:
    secret = await world.login()

    assert list(world.store.rows) == [digest(secret)]
    assert secret not in repr(world.store.rows)
    assert "refresh-0" not in repr(world.store.rows)


@pytest.mark.parametrize("secret", ["", "x" * 43, "short", "ü" * 43, "x" * 5000])
async def test_unknown_sessions_are_anonymous(world: World, secret: str) -> None:
    await world.login()

    assert await world.token(secret) is None
    assert await world.sessions.forget(world.site, secret) is None


async def test_a_session_belongs_to_one_site(world: World) -> None:
    secret = await world.login()
    other = make_site(name="press")

    assert (await world.sessions.access(other, secret)).token is None
    assert await world.sessions.forget(other, secret) is None
    assert await world.token(secret) == "access-0"


async def test_parallel_requests_share_one_refresh(world: World) -> None:
    secret = await world.login()
    world.clock.now += timedelta(minutes=10)

    tokens = await asyncio.gather(*(world.token(secret) for _ in range(50)))

    assert set(tokens) == {"access-1"}
    assert world.provider.refreshes == 1


async def test_parallel_processes_share_one_refresh(world: World) -> None:
    secret = await world.login()
    world.clock.now += timedelta(minutes=10)
    processes = [world.process() for _ in range(5)]

    results = await asyncio.gather(*(p.access(world.site, secret) for p in processes))

    assert {result.token for result in results} == {"access-1"}
    assert world.provider.refreshes == 1


async def test_a_disconnected_client_does_not_lose_the_new_tokens(world: World) -> None:
    secret = await world.login()
    world.clock.now += timedelta(minutes=10)
    world.provider.gate.clear()
    request = asyncio.create_task(world.token(secret))
    await world.provider.started.wait()

    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    world.provider.gate.set()
    await world.sessions.close()

    assert await world.token(secret) == "access-1"
    assert world.provider.refreshes == 1


async def test_a_refused_refresh_ends_the_session(world: World) -> None:
    secret = await world.login()
    world.clock.now += timedelta(minutes=10)
    world.provider.valid = "revoked"

    assert await world.token(secret) is None
    assert world.store.rows == {}


async def test_an_outage_keeps_the_session(world: World) -> None:
    secret = await world.login()
    world.provider.error = IdentityUnavailableError()

    world.clock.now += timedelta(minutes=4, seconds=45)
    assert await world.token(secret) == "access-0"

    world.clock.now += timedelta(seconds=15)
    results = await asyncio.gather(*(world.token(secret) for _ in range(5)), return_exceptions=True)
    assert [type(result) for result in results] == [IdentityUnavailableError] * 5

    world.provider.error = None
    assert await world.token(secret) == "access-1"


async def test_an_abandoned_failure_is_not_reported_by_asyncio(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    secret = await world.login()
    world.clock.now += timedelta(minutes=10)
    world.provider.gate.clear()
    world.provider.error = IdentityUnavailableError()
    request = asyncio.create_task(world.token(secret))
    await world.provider.started.wait()
    request.cancel()
    world.provider.gate.set()

    await world.sessions.close()

    assert "never retrieved" not in caplog.text


async def test_sessions_end_after_their_lifetime(world: World) -> None:
    secret = await world.login()

    for _ in range(29):
        world.clock.now += timedelta(days=1)
        assert await world.token(secret) is not None
    world.clock.now += timedelta(days=1)

    assert await world.token(secret) is None
    assert await world.sessions.purge() == 1
    assert world.store.rows == {}


async def test_a_session_does_not_outlive_the_one_in_keycloak(world: World) -> None:
    tokens = world.provider.tokens()
    short = TokenSet("a", "r", tokens.expires_at, START + timedelta(hours=1))
    secret = await world.sessions.create(world.site, IDENTITY, short)

    world.clock.now += timedelta(hours=1)

    assert await world.token(secret) is None


async def test_logout_ends_both_sessions(world: World) -> None:
    secret = await world.login()

    await world.sessions.end(world.site, secret)
    await world.sessions.end(world.site, secret)

    assert world.provider.logouts == ["refresh-0"]
    assert await world.token(secret) is None


@pytest.mark.parametrize("error", [IdentityUnavailableError(), GrantRefusedError()])
async def test_logout_works_without_keycloak(world: World, error: Exception) -> None:
    secret = await world.login()
    world.provider.error = error

    await world.sessions.end(world.site, secret)

    assert world.store.rows == {}


async def test_a_notice_ends_one_session_or_all_of_a_user(world: World) -> None:
    first = await world.login()
    second = await world.sessions.create(
        world.site, Identity("user-1", "session-2"), world.provider.tokens()
    )

    notice = LogoutNotice("lexikon", "user-1", "session-1")
    assert await world.sessions.end_by_notice(world.site, notice) == 1
    assert await world.token(first) is None
    assert await world.token(second) is not None

    notice = LogoutNotice("lexikon", "user-1", None)
    assert await world.sessions.end_by_notice(make_site(name="press"), notice) == 0
    assert await world.sessions.end_by_notice(world.site, notice) == 1
    assert await world.token(second) is None


async def test_a_database_outage_is_not_a_logout(world: World) -> None:
    secret = await world.login()
    world.store.down = True

    with pytest.raises(SessionsUnavailableError):
        await world.token(secret)
