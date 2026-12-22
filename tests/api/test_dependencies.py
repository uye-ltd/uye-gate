import pytest
from fastapi import Request

from app.api.dependencies.container import get_container


def test_a_missing_lifespan_has_a_clear_error() -> None:
    with pytest.raises(RuntimeError, match="not initialized"):
        get_container(Request({"type": "http", "state": {}}))
