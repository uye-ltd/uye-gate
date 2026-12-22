from unittest.mock import create_autospec

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, async_sessionmaker

from app.config import PostgresOrmSettings
from app.infra.storage import postgres_orm

# Driver-based mock specs detect adapter incompatibilities in the lowest-dependency CI job.


async def test_postgres_orm_client_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = create_autospec(AsyncConnection, instance=True)
    engine = create_autospec(AsyncEngine, instance=True)
    engine.connect.return_value.__aenter__.return_value = connection
    factory = create_autospec(async_sessionmaker, instance=True)
    engine_kwargs: dict[str, object] = {}

    def make_engine(_dsn: str, **kwargs: object) -> object:
        engine_kwargs.update(kwargs)
        return engine

    monkeypatch.setattr(postgres_orm, "create_async_engine", make_engine)
    monkeypatch.setattr(postgres_orm, "async_sessionmaker", lambda *_args, **_kwargs: factory)

    handle = await postgres_orm.create_handle(
        PostgresOrmSettings(dsn=SecretStr("postgresql+psycopg://localhost/test"), pool_size=2)
    )
    acquired = await handle.acquire()
    await handle.check()
    await handle.close()

    assert engine_kwargs["pool_size"] == 2
    assert acquired is factory
    connection.execute.assert_awaited_once()
    engine.dispose.assert_awaited_once()
