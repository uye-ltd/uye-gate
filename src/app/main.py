import asyncio
import contextvars
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from importlib.metadata import version
from typing import Final, TypedDict

import structlog
from fastapi import FastAPI
from fastapi.responses import Response
from fastapi.routing import APIRoute
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api.auth import router as auth_router
from app.api.backchannel import router as backchannel_router
from app.api.dependencies.storage import Storage
from app.api.errors import register_error_handlers
from app.api.health import router as health_router
from app.api.proxy import router as proxy_router
from app.bootstrap import open_gate
from app.config import Settings, load_settings
from app.container import AppContainer
from app.core.logging import configure_logging
from app.core.middleware import RequestMiddleware
from app.core.telemetry import configure_tracing
from app.infra.storage.base import StorageManager
from app.worker import purge_sessions

DISTRIBUTION: Final[str] = "uye-gate"


class State(TypedDict):
    """Lifespan state shared with requests."""

    container: AppContainer


def operation_id(route: APIRoute) -> str:
    """Generate stable OpenAPI operation IDs such as `health-live`."""
    return f"{route.tags[0]}-{route.name}" if route.tags else route.name


async def cancel(task: asyncio.Task[None]) -> None:
    """Stop a background task and wait until it has released its resources."""
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build an application with isolated settings and storage lifecycle."""
    config = settings if settings is not None else load_settings()
    docs = config.resolved_docs_enabled

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[State]:
        configure_logging(config.log_level, config.resolved_log_format)
        try:
            async with AsyncExitStack() as cleanup:
                if tracer_provider is not None:
                    cleanup.callback(tracer_provider.shutdown)
                storage = StorageManager(
                    readiness_timeout=config.readiness_timeout,
                    readiness_cache_ttl=config.readiness_cache_ttl,
                )
                await storage.open(config)
                cleanup.push_async_callback(storage.close)

                gate = await cleanup.enter_async_context(open_gate(config, storage))
                container = AppContainer(config, storage, gate)
                if gate is not None:
                    # A fresh context keeps request IDs out of the task's logs.
                    task = asyncio.create_task(
                        purge_sessions(container, gate), context=contextvars.Context()
                    )
                    cleanup.push_async_callback(cancel, task)

                structlog.get_logger().info(
                    "application_started",
                    environment=config.environment,
                    sites=sorted(config.sites),
                )
                yield {"container": container}
        finally:
            structlog.get_logger().info("application_stopped")

    application = FastAPI(
        title=config.name,
        version=version(DISTRIBUTION),
        lifespan=lifespan,
        generate_unique_id_function=operation_id,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
        # FastAPI's own spans would include the login routes and their query strings.
        telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
    )

    application.add_middleware(RequestMiddleware)

    register_error_handlers(application)
    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(backchannel_router)
    application.include_router(proxy_router)

    @application.get("/metrics", include_in_schema=False)
    async def metrics(storage: Storage) -> Response:
        """Serve Prometheus metrics on the internal application port."""
        await storage.readiness()
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    tracer_provider = configure_tracing(application, config.otlp_endpoint, config.name)
    return application
