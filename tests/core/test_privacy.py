import json
import logging
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core.logging import configure_logging
from app.core.telemetry import UNTRACED_URLS
from tests.backend import FakeBackend
from tests.conftest import log_in
from tests.realm import FakeRealm


@pytest.fixture
def spans(gate: TestClient) -> Iterator[InMemorySpanExporter]:
    """Trace the running gate into memory."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    assert isinstance(gate.app, FastAPI)
    gate.app.middleware_stack = None
    FastAPIInstrumentor.instrument_app(
        gate.app, tracer_provider=provider, excluded_urls=UNTRACED_URLS
    )
    yield exporter
    FastAPIInstrumentor.uninstrument_app(gate.app)


def test_logins_leave_no_secrets_in_logs_or_traces(
    gate: TestClient,
    realm: FakeRealm,
    backend: FakeBackend,
    spans: InMemorySpanExporter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    logging.getLogger().setLevel(logging.DEBUG)
    realm.access_lifespan = 1
    location = gate.get("/auth/login").headers["Location"]
    parameters = realm.authorize(location)
    gate.get("/auth/callback", params=parameters)
    secret = gate.cookies["__Host-uye-session"]
    gate.get("/api/x")
    gate.get("/auth/callback", params={"code": "late-code", "state": "late-state"})
    logout_token = realm.logout_token()
    gate.post("/internal/backchannel-logout", data={"logout_token": logout_token})
    log_in(gate, realm)
    realm.down = True
    gate.get("/api/x")
    gate.get("/auth/callback", params={"error": "x", "error_description": "private-text"})

    recorded = caplog.text + json.dumps(
        [json.loads(span.to_json()) for span in spans.get_finished_spans()]
    )
    assert "keycloak_unreachable" in recorded
    assert "/api/" in recorded
    for value in (
        parameters["code"],
        parameters["state"],
        secret,
        logout_token,
        "late-code",
        "late-state",
        "access-1",
        "access-2",
        "refresh-1",
        "lexikon-secret",
        "private-text",
    ):
        assert value not in recorded
    names = {span.name for span in spans.get_finished_spans()}
    assert names
    assert not [name for name in names if "/auth/" in name or "/internal/" in name]


def test_only_the_configured_instrumentation_traces(
    gate: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)

    gate.get("/auth/callback", params={"code": "late-code"})

    assert not exporter.get_finished_spans()


def test_the_trace_continues_in_the_backend(
    gate: TestClient, backend: FakeBackend, spans: InMemorySpanExporter
) -> None:
    incoming = f"00-{'a' * 32}-{'b' * 16}-01"

    gate.get("/api/x", headers={"traceparent": incoming})

    sent = backend.headers.get_list("traceparent")
    assert len(sent) == 1
    assert sent[0].split("-")[1] == "a" * 32
    assert sent[0].split("-")[2] != "b" * 16
    assert trace.get_current_span() is trace.INVALID_SPAN


def test_http_client_logs_stay_off_at_debug_level() -> None:
    configure_logging("DEBUG", "json")

    for name in ("httpx2", "httpcore2.http11", "httpcore2.connection"):
        assert not logging.getLogger(name).isEnabledFor(logging.INFO)


def test_console_tracebacks_show_no_local_variables(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "console")
    token = "-".join(["local", "secret"])

    try:
        raise RuntimeError("boom")
    except RuntimeError:
        logging.getLogger("test").exception("failed")

    output = capsys.readouterr().out
    assert "boom" in output
    assert token not in output
