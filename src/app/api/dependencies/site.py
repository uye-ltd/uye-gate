from typing import Annotated

from fastapi import Depends, Request

from app.api.dependencies.container import get_container
from app.container import AppContainer, Gate
from app.services.errors import UnknownSiteError
from app.services.sites import Site


def get_gate(container: Annotated[AppContainer, Depends(get_container)]) -> Gate:
    """Return the gate, which exists only when sites are configured."""
    if container.gate is None:
        raise UnknownSiteError
    return container.gate


ActiveGate = Annotated[Gate, Depends(get_gate)]


def get_site(request: Request, gate: ActiveGate) -> Site:
    """Return the site whose host name the request names exactly."""
    site = gate.sites.get(request.headers.get("host", "").lower())
    if site is None:
        raise UnknownSiteError
    return site


CurrentSite = Annotated[Site, Depends(get_site)]
