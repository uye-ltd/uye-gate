import re
from collections.abc import Iterator
from typing import Final, Literal, Self, get_origin

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, SettingsConfigDict

URL_PATTERN: Final[str] = r"^https?://[^?#@\s]*[^/?#@\s]$"


class PostgresOrmSettings(BaseModel):
    """SQLAlchemy async engine used by the ORM adapters and Alembic."""

    dsn: SecretStr = Field(description="SQLAlchemy URL, for example postgresql+psycopg://...")
    migration_dsn: SecretStr | None = Field(
        default=None,
        description="SQLAlchemy URL of the schema owner, for migrations; defaults to `dsn`",
    )
    pool_size: int = Field(default=5, ge=1, description="Persistent connections in the pool")
    max_overflow: int = Field(default=10, ge=0, description="Extra connections above pool_size")
    pool_timeout: float = Field(default=10.0, gt=0, description="Seconds to wait for a pooled one")
    connect_timeout: int = Field(default=5, gt=0, description="Seconds to establish a connection")


class KeycloakSettings(BaseModel):
    """Realm whose users the gate logs in."""

    issuer: str = Field(
        pattern=URL_PATTERN,
        description="Public realm URL; the `iss` claim and the base of the login page",
    )
    internal_url: str = Field(
        pattern=URL_PATTERN,
        description="Realm URL on the container network, for tokens, keys and logout",
    )
    timeout: float = Field(default=5.0, gt=0, description="Seconds for one request to Keycloak")


class SessionSettings(BaseModel):
    """Browser sessions and their Keycloak tokens."""

    lifetime: int = Field(
        default=30 * 86400,
        gt=0,
        description="Seconds until a session ends, however active it is",
    )
    refresh_leeway: int = Field(
        default=30,
        ge=0,
        description="Seconds before its expiry at which an access token is renewed",
    )
    cleanup_interval: float = Field(
        default=3600.0,
        gt=0,
        description="Seconds between deletions of expired sessions",
    )


class SiteSettings(BaseModel):
    """One site: its host name, its Keycloak client and its backend."""

    host: str = Field(
        pattern=r"^[a-z0-9-]+(\.[a-z0-9-]+)+$",
        description="Exact public host name, for example lexikon.uye.rocks",
    )
    upstream: str = Field(
        pattern=r"^https?://[^/?#@\s]+$",
        description="Backend origin without a path, for example http://lexikon-api:8000",
    )
    client_id: str = Field(min_length=1, description="Keycloak client of this site")
    client_secret: SecretStr = Field(min_length=1, description="Secret of the Keycloak client")
    acr_values: str | None = Field(
        default=None,
        pattern=r"^\S+( \S+)*$",
        description="Authentication levels, separated by spaces; a login must reach one of them",
    )
    max_body_bytes: int = Field(
        default=1024 * 1024,
        ge=0,
        description="Largest accepted request body",
    )
    response_timeout: float = Field(
        default=60.0,
        gt=0,
        description="Seconds of silence allowed from the backend",
    )


class Settings(BaseSettings):
    """Load application and optional storage settings from the environment."""

    model_config = SettingsConfigDict(
        env_prefix="APP_",
        env_file=".env",
        env_nested_delimiter="__",
        extra="ignore",
        # Validation errors would otherwise print the secrets that were passed in.
        hide_input_in_errors=True,
    )

    name: str = Field(default="UYE Gate", description="OpenAPI title and telemetry service name")
    environment: Literal["development", "production", "test"] = Field(
        default="development",
        description="Deployment environment",
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        description="Root log level",
    )
    log_format: Literal["json", "console"] | None = Field(
        default=None,
        description="Log renderer; console in development and json otherwise",
    )
    docs_enabled: bool | None = Field(
        default=None,
        description="Serve /docs and /openapi.json; disabled in production",
    )
    otlp_endpoint: str | None = Field(
        default=None,
        description="OTLP/HTTP traces endpoint; tracing is off when unset",
    )
    readiness_timeout: float = Field(
        default=2.0,
        gt=0,
        description="Seconds allowed for each storage readiness probe",
    )
    readiness_cache_ttl: float = Field(
        default=5.0,
        ge=0,
        description="Seconds to reuse the last readiness result",
    )
    encryption_key: SecretStr | None = Field(
        default=None,
        description="Encrypts stored tokens and login cookies; 64 hexadecimal characters",
    )
    encryption_key_previous: SecretStr | None = Field(
        default=None,
        description="Former encryption key, still accepted for decryption during a rotation",
    )
    postgres_orm: PostgresOrmSettings | None = None
    keycloak: KeycloakSettings | None = None
    session: SessionSettings = SessionSettings()
    sites: dict[str, SiteSettings] = Field(default_factory=dict)

    @field_validator("encryption_key", "encryption_key_previous")
    @classmethod
    def check_key(cls, value: SecretStr | None) -> SecretStr | None:
        """Require a 32-byte key in hexadecimal form."""
        if value is not None and not re.fullmatch(r"[0-9a-f]{64}", value.get_secret_value()):
            raise ValueError("must be 64 lowercase hexadecimal characters")
        return value

    @model_validator(mode="after")
    def check_sites(self) -> Self:
        """Require everything a site needs, and one client and host per site."""
        if not self.sites:
            return self
        for name in ("postgres_orm", "keycloak", "encryption_key"):
            if getattr(self, name) is None:
                raise ValueError(f"{name} is required when sites are configured")
        for name in ("host", "client_id"):
            if len({getattr(site, name) for site in self.sites.values()}) != len(self.sites):
                raise ValueError(f"every site needs its own {name}")
        return self

    @property
    def resolved_log_format(self) -> Literal["json", "console"]:
        """Select the explicit log format or the environment default."""
        if self.log_format is not None:
            return self.log_format
        return "console" if self.environment == "development" else "json"

    @property
    def resolved_docs_enabled(self) -> bool:
        """Select the explicit docs setting or the environment default."""
        if self.docs_enabled is not None:
            return self.docs_enabled
        return self.environment != "production"


def nested_model(field: FieldInfo) -> type[BaseModel] | None:
    """Return the settings model of an optional nested section, if the field is one."""
    for candidate in getattr(field.annotation, "__args__", (field.annotation,)):
        if isinstance(candidate, type) and issubclass(candidate, BaseModel):
            return candidate
    return None


def env_fields(
    model: type[BaseModel] = Settings,
    prefix: str = "APP_",
) -> Iterator[tuple[str, FieldInfo]]:
    """Yield every leaf setting with its environment variable name."""
    for name, field in model.model_fields.items():
        variable = f"{prefix}{name.upper()}"
        section = nested_model(field)
        if section is None:
            yield variable, field
        elif get_origin(field.annotation) is dict:
            yield from env_fields(section, f"{variable}__<NAME>__")
        else:
            yield from env_fields(section, f"{variable}__")


def load_settings() -> Settings:
    """Load environment and .env settings for one application instance."""
    return Settings()
