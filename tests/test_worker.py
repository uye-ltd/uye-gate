import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from app import worker
from app.config import SessionSettings, Settings
from app.container import AppContainer
from app.infra.storage.base import StorageManager
from app.worker import purge_sessions


async def test_cleanup_continues_after_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    gate, logger = MagicMock(), MagicMock()
    monkeypatch.setattr(worker, "logger", logger)
    gate.sessions.purge = AsyncMock(side_effect=[RuntimeError("down"), 3, asyncio.CancelledError])
    settings = Settings(session=SessionSettings(cleanup_interval=0.001))
    container = AppContainer(settings, StorageManager())

    with pytest.raises(asyncio.CancelledError):
        await purge_sessions(container, gate)

    assert gate.sessions.purge.await_count == 3
    logger.exception.assert_called_once_with("session_cleanup_failed")
