import logging
import os
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2
import pytest
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import bootstrap
from app.config import KeycloakSettings, PostgresOrmSettings, Settings, SiteSettings
from app.infra.keycloak import create_client
from app.infra.storage import base, sessions
from app.main import create_app
from app.services.sites import Site
from tests.backend import FakeBackend
from tests.fakes import FakeStore, make_handle
from tests.realm import INTERNAL, ISSUER, FakeRealm

LEXIKON = "lexikon.example.test"
PRESS = "press.example.test"


def make_site(name: str = "lexikon", acr_values: str | None = None) -> Site:
    """Build a site of the test realm."""
    return Site(
        name=name,
        host=f"{name}.example.test",
        upstream=f"http://{name}-api:8000",
        client_id=name,
        client_secret=f"{name}-secret",
        acr_values=acr_values,
        max_body_bytes=1000,
        response_timeout=5.0,
    )


def site_settings(
    name: str, max_body_bytes: int = 1024 * 1024, acr_values: str | None = None
) -> SiteSettings:
    """Build the settings of a site of the test realm."""
    return SiteSettings(
        host=f"{name}.example.test",
        upstream=f"http://{name}-api:8000",
        client_id=name,
        client_secret=SecretStr(f"{name}-secret"),
        max_body_bytes=max_body_bytes,
        acr_values=acr_values,
    )


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--live", action="store_true", help="collect tests/integration")


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    if collection_path.name == "integration" and collection_path.parent.name == "tests":
        return not config.getoption("--live")
    return None


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep the developer's APP_* variables and .env file out of every test."""
    for name in list(os.environ):
        if name.startswith("APP_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """Undo the global logging setup that every application lifespan performs."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    config = structlog.get_config()

    yield

    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers = handlers
    root.setLevel(level)  # Unlike assigning .level, this clears cached isEnabledFor results.
    structlog.configure(**config)


@pytest.fixture
def settings() -> Settings:
    """Provide settings for an isolated test application."""
    return Settings(environment="test", readiness_cache_ttl=0)


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    """Create an application from the test settings."""
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """Run an application lifespan for HTTP tests."""
    with TestClient(app, base_url="http://localhost") as test_client:
        yield test_client


@pytest.fixture
def fake_backends(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Replace all backend factories with one configurable mock."""
    create_handle = AsyncMock()
    monkeypatch.setattr(
        base, "import_module", lambda _: SimpleNamespace(create_handle=create_handle)
    )
    return create_handle


@pytest.fixture
def realm() -> FakeRealm:
    """Provide the Keycloak realm of the gate."""
    return FakeRealm(secrets={"lexikon": "lexikon-secret", "press": "press-secret"})


@pytest.fixture
def backend() -> FakeBackend:
    """Provide the backend of every site."""
    return FakeBackend()


@pytest.fixture
def store() -> FakeStore:
    """Provide the session database of the gate."""
    return FakeStore()


@pytest.fixture
def gate_settings() -> Settings:
    """Configure two sites."""
    return Settings(
        environment="test",
        readiness_cache_ttl=0,
        encryption_key=SecretStr("ab" * 32),
        postgres_orm=PostgresOrmSettings(dsn=SecretStr("postgresql+psycopg://localhost")),
        keycloak=KeycloakSettings(issuer=ISSUER, internal_url=INTERNAL),
        sites={
            "lexikon": site_settings("lexikon", max_body_bytes=1000),
            "press": site_settings("press", acr_values="2"),
        },
    )


@pytest.fixture
def gate_app(
    gate_settings: Settings,
    realm: FakeRealm,
    backend: FakeBackend,
    store: FakeStore,
    monkeypatch: pytest.MonkeyPatch,
) -> FastAPI:
    """Create the gate with its network and database replaced."""
    client = create_client(5.0)
    client._transport = httpx2.MockTransport(realm.handle)
    monkeypatch.setattr(bootstrap, "create_client", lambda _: client)
    monkeypatch.setattr(bootstrap, "create_transport", lambda: backend)
    monkeypatch.setattr(sessions, "PostgresSessionStore", lambda *_: store)
    return create_app(gate_settings)


@pytest.fixture
def gate(gate_app: FastAPI, fake_backends: AsyncMock) -> Iterator[TestClient]:
    """Run the gate and act as a browser on the Lexikon site."""
    fake_backends.return_value = make_handle(object())
    with TestClient(gate_app, base_url=f"https://{LEXIKON}", follow_redirects=False) as browser:
        yield browser


@pytest.fixture
def signed_in(gate: TestClient, realm: FakeRealm) -> TestClient:
    """Log the test client in."""
    log_in(gate, realm)
    return gate


def log_in(
    client: TestClient, realm: FakeRealm, next_path: str = "/", route: str = "/auth/login"
) -> httpx2.Response:
    """Complete a login and return the callback's response."""
    location = client.get(route, params={"next": next_path}).headers["Location"]
    return client.get("/auth/callback", params=realm.authorize(location))
