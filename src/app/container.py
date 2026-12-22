from collections.abc import Mapping
from dataclasses import dataclass
from typing import final

from app.config import Settings
from app.infra.crypto import Cipher
from app.infra.storage.base import StorageManager
from app.infra.upstream import Upstream
from app.services.login import IdentityProvider
from app.services.sessions import Sessions
from app.services.sites import Site


@final
@dataclass(frozen=True)
class Gate:
    """Hold what the configured sites share."""

    sites: Mapping[str, Site]
    provider: IdentityProvider
    sessions: Sessions
    login_cipher: Cipher
    upstream: Upstream


@final
@dataclass(frozen=True)
class AppContainer:
    """Hold the settings and adapters owned by one application."""

    settings: Settings
    storage: StorageManager
    gate: Gate | None = None
