from typing import Annotated

from fastapi import Depends

from app.api.dependencies.container import get_container
from app.container import AppContainer
from app.infra.storage.base import StorageManager


def get_storage(container: Annotated[AppContainer, Depends(get_container)]) -> StorageManager:
    """Return storage bound during the application lifespan."""
    return container.storage


Storage = Annotated[StorageManager, Depends(get_storage)]
