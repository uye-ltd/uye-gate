from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from app.config import Settings, SiteSettings
from app.container import Gate
from app.infra.crypto import Cipher
from app.infra.keycloak import Keycloak, create_client
from app.infra.storage.base import POSTGRES_ORM, StorageManager
from app.infra.upstream import Upstream, create_transport
from app.services.sessions import Sessions
from app.services.sites import Site


def create_site(name: str, settings: SiteSettings) -> Site:
    """Convert the settings of one site."""
    return Site(
        name=name,
        host=settings.host,
        upstream=settings.upstream,
        client_id=settings.client_id,
        client_secret=settings.client_secret.get_secret_value(),
        acr_values=settings.acr_values,
        max_body_bytes=settings.max_body_bytes,
        response_timeout=settings.response_timeout,
    )


@asynccontextmanager
async def open_gate(settings: Settings, storage: StorageManager) -> AsyncIterator[Gate | None]:
    """Connect the configured sites to Keycloak, the database and their backends."""
    if not settings.sites:
        yield None
        return
    if settings.keycloak is None or settings.encryption_key is None:
        raise RuntimeError("Settings validation was bypassed")
    from app.infra.storage.sessions import PostgresSessionStore  # noqa: PLC0415 - optional extra

    keys = [
        key.get_secret_value()
        for key in (settings.encryption_key, settings.encryption_key_previous)
        if key is not None
    ]
    sites = [create_site(name, site) for name, site in settings.sites.items()]
    store = PostgresSessionStore(await storage.get(POSTGRES_ORM), Cipher("session-tokens", *keys))
    upstream = Upstream(create_transport())
    async with create_client(settings.keycloak.timeout) as client:
        provider = Keycloak(settings.keycloak, client, [site.client_id for site in sites])
        sessions = Sessions(
            provider,
            store,
            lifetime=timedelta(seconds=settings.session.lifetime),
            leeway=timedelta(seconds=settings.session.refresh_leeway),
        )
        try:
            yield Gate(
                sites={site.host: site for site in sites},
                provider=provider,
                sessions=sessions,
                login_cipher=Cipher("login-attempt", *keys),
                upstream=upstream,
            )
        finally:
            await sessions.close()
            await upstream.close()
