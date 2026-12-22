import asyncio

import structlog

from app.container import AppContainer, Gate

logger = structlog.get_logger()


async def purge_sessions(container: AppContainer, gate: Gate) -> None:
    """Delete expired sessions periodically until cancelled; a failed run is repeated later."""
    while True:
        try:
            removed = await gate.sessions.purge()
            logger.info("expired_sessions_removed", sessions=removed)
        except Exception:
            logger.exception("session_cleanup_failed")
        await asyncio.sleep(container.settings.session.cleanup_interval)
