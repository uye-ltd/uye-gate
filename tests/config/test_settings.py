import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Final

import pytest
from pydantic import ValidationError

from app.config import Settings, load_settings
from app.config.settings import env_fields

ENV_EXAMPLE: Final[Path] = Path(__file__).parents[2] / ".env.example"


KEY = "ab" * 32

SITE: Final[Mapping[str, str]] = {
    "APP_POSTGRES_ORM__DSN": "postgresql+psycopg://user:hunter2@db/gate",
    "APP_ENCRYPTION_KEY": KEY,
    "APP_KEYCLOAK__ISSUER": "https://auth.example.test/realms/uye",
    "APP_KEYCLOAK__INTERNAL_URL": "http://keycloak:8080/realms/uye",
    "APP_SITES__LEXIKON__HOST": "lexikon.example.test",
    "APP_SITES__LEXIKON__UPSTREAM": "http://lexikon-api:8000",
    "APP_SITES__LEXIKON__CLIENT_ID": "lexikon",
    "APP_SITES__LEXIKON__CLIENT_SECRET": "hunter2",
}


def test_defaults_need_no_environment() -> None:
    settings = load_settings()

    assert settings.name == "UYE Gate"
    assert settings.log_level == "INFO"
    assert settings.postgres_orm is None
    assert settings.sites == {}
    assert settings.session.lifetime == 30 * 86400


def test_sites_need_only_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    second = {
        "APP_SITES__PRESS__HOST": "press.example.test",
        "APP_SITES__PRESS__UPSTREAM": "http://press:8000",
        "APP_SITES__PRESS__CLIENT_ID": "press",
        "APP_SITES__PRESS__CLIENT_SECRET": "hunter2",
        "APP_SITES__PRESS__MAX_BODY_BYTES": "31457280",
        "APP_SITES__PRESS__ACR_VALUES": "2",
    }
    for name, value in {**SITE, **second}.items():
        monkeypatch.setenv(name, value)

    settings = load_settings()

    assert set(settings.sites) == {"lexikon", "press"}
    assert settings.sites["lexikon"].max_body_bytes == 1024 * 1024
    assert settings.sites["press"].max_body_bytes == 30 * 1024 * 1024
    assert [site.acr_values for site in settings.sites.values()] == [None, "2"]
    assert "hunter2" not in repr(settings)
    assert KEY not in repr(settings)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"APP_POSTGRES_ORM__DSN": None}, "postgres_orm is required"),
        ({"APP_ENCRYPTION_KEY": None}, "encryption_key is required"),
        ({"APP_ENCRYPTION_KEY": "hunter2"}, "64 lowercase hexadecimal"),
        ({"APP_ENCRYPTION_KEY_PREVIOUS": "hunter2"}, "64 lowercase hexadecimal"),
        ({"APP_KEYCLOAK__ISSUER": "https://auth.example.test/"}, "issuer"),
        ({"APP_SITES__LEXIKON__HOST": "https://lexikon.example.test"}, "host"),
        ({"APP_SITES__LEXIKON__HOST": "Lexikon.example.test"}, "host"),
        ({"APP_SITES__LEXIKON__UPSTREAM": "http://lexikon-api:8000/api"}, "upstream"),
        ({"APP_SITES__LEXIKON__CLIENT_SECRET": ""}, "client_secret"),
        ({"APP_SITES__LEXIKON__CLIENT_SECRET": None}, "client_secret"),
        ({"APP_SITES__LEXIKON__ACR_VALUES": ""}, "acr_values"),
    ],
)
def test_incomplete_sites_stop_the_start_without_showing_secrets(
    monkeypatch: pytest.MonkeyPatch, changes: Mapping[str, str | None], message: str
) -> None:
    for name, value in {**SITE, **changes}.items():
        if value is not None:
            monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError, match=message) as error:
        load_settings()

    assert "hunter2" not in str(error.value)
    assert KEY not in str(error.value)


@pytest.mark.parametrize("shared", ["HOST", "CLIENT_ID"])
def test_sites_share_neither_host_nor_client(monkeypatch: pytest.MonkeyPatch, shared: str) -> None:
    second = {
        "APP_SITES__PRESS__HOST": "press.example.test",
        "APP_SITES__PRESS__UPSTREAM": "http://press:8000",
        "APP_SITES__PRESS__CLIENT_ID": "press",
        "APP_SITES__PRESS__CLIENT_SECRET": "x",
        f"APP_SITES__PRESS__{shared}": SITE[f"APP_SITES__LEXIKON__{shared}"],
    }
    for name, value in {**SITE, **second}.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError, match="every site needs its own"):
        load_settings()


def test_process_environment_overrides_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    Path(".env").write_text("APP_NAME=From file\nAPP_LOG_LEVEL=WARNING\n")
    monkeypatch.setenv("APP_NAME", "From process")

    settings = Settings()

    assert settings.name == "From process"
    assert settings.log_level == "WARNING"


def test_environment_derived_defaults() -> None:
    development = Settings()
    production = Settings(environment="production")

    assert development.resolved_log_format == "console"
    assert development.resolved_docs_enabled is True
    assert production.resolved_log_format == "json"
    assert production.resolved_docs_enabled is False
    assert Settings(environment="production", docs_enabled=True).resolved_docs_enabled is True


def test_env_example_documents_every_setting() -> None:
    example = ENV_EXAMPLE.read_text().replace("__LEXIKON__", "__<NAME>__")
    documented = set(re.findall(r"^#? ?(APP_[A-Z_<>]+)=", example, re.MULTILINE))
    settings = {name for name, _ in env_fields()}

    assert settings - documented == set(), "add new settings to .env.example"
    assert documented - settings == {"APP_PORT"}, "remove stale settings from .env.example"


def test_no_app_variables_leak_into_tests() -> None:
    assert not [name for name in os.environ if name.startswith("APP_")]


def test_every_setting_has_a_description() -> None:
    assert [name for name, field in env_fields() if not field.description] == []
