from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.api.errors import http_error, service_error, status_for_error
from app.services.errors import IdentityUnavailableError, ServiceError, UnknownSiteError


def log_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    """Extract structured events from captured log records."""
    return [record.msg for record in caplog.records if isinstance(record.msg, dict)]


def test_unknown_route_is_problem_json(client: TestClient) -> None:
    response = client.get("/missing")

    assert response.status_code == 404
    assert response.json()["title"] == "Not Found"


def test_unhandled_error_is_logged_once_with_request_id(
    app: FastAPI,
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret internals")

    request_id = str(uuid4())
    response = client.get("/boom", headers={"X-Request-ID": request_id})

    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == request_id
    assert "secret internals" not in response.text
    assert response.json()["request_id"] == request_id

    events = log_events(caplog)
    errors = [event for event in events if event["event"] == "unhandled_error"]
    assert len(errors) == 1
    assert errors[0]["request_id"] == request_id
    access = [event for event in events if event["event"] == "http_request"]
    assert access[-1]["status"] == 500


def test_access_log_skips_probes_and_records_client(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.clear()
    client.get("/live")
    client.get("/ready")
    client.get("/api/v1/words?q=private")

    access = [e for e in log_events(caplog) if e["event"] == "http_request"]
    assert [event["route"] for event in access] == ["/api/{path}"]
    assert access[0]["client"] == "testclient"
    assert "private" not in caplog.text


def test_status_for_error_resolves_subclasses() -> None:
    assert status_for_error(IdentityUnavailableError()) == 503
    assert status_for_error(UnknownSiteError()) == 421
    assert status_for_error(ServiceError()) == 500


async def test_handlers_reject_other_exceptions() -> None:
    request = Request({"type": "http", "path": "/", "headers": []})

    with pytest.raises(TypeError):
        await http_error(request, ValueError())
    with pytest.raises(TypeError):
        await service_error(request, ValueError())
