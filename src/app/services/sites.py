from dataclasses import dataclass, field
from typing import final


@final
@dataclass(frozen=True, slots=True)
class Site:
    """One site behind the gate, with its Keycloak client and backend."""

    name: str
    host: str
    upstream: str
    client_id: str
    client_secret: str = field(repr=False)
    acr_values: str | None
    max_body_bytes: int
    response_timeout: float

    @property
    def origin(self) -> str:
        """Return the only origin whose pages may change state here."""
        return f"https://{self.host}"

    @property
    def redirect_uri(self) -> str:
        """Return the login callback registered in Keycloak."""
        return f"{self.origin}/auth/callback"
