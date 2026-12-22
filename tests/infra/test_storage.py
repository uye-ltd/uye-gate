import asyncio
from typing import Final
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import PostgresOrmSettings, Settings
from app.infra.storage import base
from app.infra.storage.base import (
    POSTGRES_ORM,
    BackendSpec,
    StorageHandle,
    StorageManager,
    StorageNotConfiguredError,
    StorageUnavailableError,
)
from app.main import create_app
from tests.fakes import make_handle

ORM_SETTINGS: Final[PostgresOrmSettings] = PostgresOrmSettings(
    dsn=SecretStr("postgresql+psycopg://localhost")
)
SECOND: Final[BackendSpec[object]] = BackendSpec("second", "second", "second", frozenset())


class TwoBackendSettings(Settings):
    """Add a second backend to test ordering and partial failures."""

    second: PostgresOrmSettings | None = None


@pytest.fixture
def two_backends(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setattr(base, "BACKENDS", (POSTGRES_ORM, SECOND))
    return TwoBackendSettings(postgres_orm=ORM_SETTINGS, second=ORM_SETTINGS)


async def test_manager_opens_probes_and_closes(fake_backends: AsyncMock) -> None:
    client = object()
    check = AsyncMock()
    close = AsyncMock()
    fake_backends.return_value = make_handle(client, check, close)
    manager = StorageManager()

    await manager.open(Settings(postgres_orm=ORM_SETTINGS))

    fake_backends.assert_awaited_once_with(ORM_SETTINGS)
    assert await manager.get(POSTGRES_ORM) is client
    assert await manager.readiness() == {"postgres_orm": "ok"}

    check.side_effect = ConnectionError("down")

    assert await manager.readiness() == {"postgres_orm": "unavailable"}

    await manager.close()

    close.assert_awaited_once()
    assert manager.handles == {}


async def test_get_reports_missing_and_unreachable_backends() -> None:
    manager = StorageManager()

    with pytest.raises(StorageNotConfiguredError, match="postgres_orm is not configured"):
        await manager.get(POSTGRES_ORM)

    failing = AsyncMock(side_effect=ConnectionError("down"))
    manager.handles["postgres_orm"] = StorageHandle(
        acquire=failing, check=AsyncMock(), close=AsyncMock()
    )

    with pytest.raises(StorageUnavailableError, match="postgres_orm is unavailable"):
        await manager.get(POSTGRES_ORM)


async def test_readiness_is_cached_and_bounded() -> None:
    check = AsyncMock()
    manager = StorageManager(readiness_cache_ttl=60)
    manager.handles["postgres_orm"] = make_handle(object(), check)

    assert await manager.readiness() == {"postgres_orm": "ok"}
    assert await manager.readiness() == {"postgres_orm": "ok"}
    check.assert_awaited_once()

    async def hang() -> None:
        await asyncio.sleep(10)

    slow = StorageManager(readiness_timeout=0.01)
    slow.handles["postgres_orm"] = make_handle(object(), hang)

    assert await slow.readiness() == {"postgres_orm": "unavailable"}


def test_ready_is_503_for_unavailable_backend(fake_backends: AsyncMock) -> None:
    check = AsyncMock(side_effect=ConnectionError("down"))
    fake_backends.return_value = make_handle(object(), check)
    settings = Settings(
        environment="test",
        readiness_cache_ttl=0,
        postgres_orm=ORM_SETTINGS,
        encryption_key=SecretStr("ab" * 32),
    )

    with TestClient(create_app(settings), base_url="http://localhost") as client:
        assert client.get("/live").status_code == 200

        response = client.get("/ready")

        assert response.status_code == 503
        assert response.json()["dependencies"] == {"postgres_orm": "unavailable"}
        assert 'app_storage_available{backend="postgres_orm"} 0.0' in client.get("/metrics").text

        check.side_effect = None

        assert 'app_storage_available{backend="postgres_orm"} 1.0' in client.get("/metrics").text


async def test_missing_extra_has_actionable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(_: str) -> None:
        raise ModuleNotFoundError("No module named 'sqlalchemy'", name="sqlalchemy")

    monkeypatch.setattr(base, "import_module", missing)

    with pytest.raises(RuntimeError, match="Install the 'postgres-orm' extra"):
        await StorageManager().open(Settings(postgres_orm=ORM_SETTINGS))


async def test_missing_driver_during_client_creation_has_actionable_error(
    fake_backends: AsyncMock,
) -> None:
    fake_backends.side_effect = ModuleNotFoundError("No module named 'psycopg'", name="psycopg")

    with pytest.raises(RuntimeError, match="Install the 'postgres-orm' extra"):
        await StorageManager().open(Settings(postgres_orm=ORM_SETTINGS))


async def test_adapter_import_error_is_not_reported_as_missing_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(_: str) -> None:
        raise ModuleNotFoundError("No module named 'internal'", name="internal")

    monkeypatch.setattr(base, "import_module", broken)

    with pytest.raises(ModuleNotFoundError, match="internal"):
        await StorageManager().open(Settings(postgres_orm=ORM_SETTINGS))


async def test_partial_startup_closes_created_clients(
    fake_backends: AsyncMock,
    two_backends: Settings,
) -> None:
    close = AsyncMock(side_effect=RuntimeError("close failed"))
    fake_backends.side_effect = [make_handle(object(), close=close), RuntimeError("create failed")]
    manager = StorageManager()

    with pytest.raises(RuntimeError, match="create failed"):
        await manager.open(two_backends)

    close.assert_awaited_once()
    assert manager.handles == {}


async def test_close_releases_every_client_after_one_close_fails(
    fake_backends: AsyncMock,
    two_backends: Settings,
) -> None:
    closed: list[str] = []

    async def close_first() -> None:
        closed.append("first")

    async def close_second() -> None:
        closed.append("second")
        raise RuntimeError("close failed")

    fake_backends.side_effect = [
        make_handle(object(), close=close_first),
        make_handle(object(), close=close_second),
    ]
    manager = StorageManager()
    await manager.open(two_backends)

    await manager.close()

    assert closed == ["second", "first"]
    assert manager.handles == {}
