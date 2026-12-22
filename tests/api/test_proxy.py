import logging
from collections.abc import Iterator
from uuid import uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect, Request

from tests.backend import FakeBackend, ResponseBody
from tests.conftest import LEXIKON, PRESS, log_in
from tests.fakes import FakeStore
from tests.realm import FakeRealm

ORIGIN = {"Origin": f"https://{LEXIKON}"}
SESSION = "__Host-uye-session"


def test_anonymous_requests_reach_the_backend_without_a_token(
    gate: TestClient, backend: FakeBackend, store: FakeStore
) -> None:
    store.down = True

    response = gate.get("/api/v1/public?q=a%20b&q=%2F")

    assert response.json() == {"path": "/api/v1/public?q=a%20b&q=%2F", "size": 0}
    assert str(backend.requests[0].url).startswith("http://lexikon-api:8000/")
    assert backend.headers["Host"] == LEXIKON
    assert "Authorization" not in backend.headers
    assert "Transfer-Encoding" not in backend.headers


def test_the_host_selects_the_backend(gate: TestClient, backend: FakeBackend) -> None:
    gate.get("/api/x", headers={"Host": PRESS.upper()})

    assert backend.requests[0].url.host == "press-api"
    assert backend.headers["Host"] == PRESS


def test_client_supplied_identity_never_arrives(
    signed_in: TestClient, backend: FakeBackend
) -> None:
    forged = {
        "Authorization": "Bearer stolen",
        "Proxy-Authorization": "Basic x",
        "X-Forwarded-For": "1.2.3.4",
        "X-Forwarded-Host": "evil.example",
        "X-Forwarded-Proto": "http",
        "X-Forwarded-User": "admin",
        "X-Forwarded-Access-Token": "x",
        "X_Forwarded_User": "admin",
        "Forwarded": "for=1.2.3.4",
        "X-Real-IP": "1.2.3.4",
        "True-Client-IP": "1.2.3.4",
        "CF-Connecting-IP": "1.2.3.4",
        "X-Client-IP": "1.2.3.4",
        "Remote-User": "admin",
        "X-Remote-User": "admin",
        "X-Auth-Request-Email": "admin@example.test",
        "X-User": "admin",
        "X-User-Id": "1",
        "X-Email": "admin@example.test",
        "X-Groups": "admin",
        "X-Original-URL": "/admin",
        "X-Rewrite-URL": "/admin",
        "X-HTTP-Method-Override": "DELETE",
        "Connection": "close, X-Secret",
        "X-Secret": "hop",
        "Upgrade": "websocket",
        "TE": "trailers",
    }

    signed_in.get("/api/x", headers={**forged, "X-Lexikon-Client": "1", "Accept": "text/x"})

    sent = {name for name, _ in backend.headers.multi_items()}
    assert sent <= {
        "accept",
        "accept-encoding",
        "authorization",
        "host",
        "user-agent",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "x-lexikon-client",
        "x-request-id",
    }
    assert backend.headers["Authorization"] == "Bearer access-1"
    assert backend.headers["X-Forwarded-For"] == "testclient"
    assert backend.headers["X-Forwarded-Host"] == LEXIKON
    assert backend.headers["X-Forwarded-Proto"] == "https"
    assert backend.headers["X-Lexikon-Client"] == "1"
    assert backend.headers["Accept"] == "text/x"


def test_only_cookies_of_the_backend_arrive(signed_in: TestClient, backend: FakeBackend) -> None:
    secret = signed_in.cookies[SESSION]
    headers = {"Cookie": f"lexikon_session=a=b; {SESSION}={secret};__Host-uye-login=x; theme=dark"}

    signed_in.get("/api/x", headers=headers)

    assert backend.headers["Cookie"] == "lexikon_session=a=b; theme=dark"
    assert backend.headers["Authorization"] == "Bearer access-1"

    signed_in.get("/api/x")
    assert "Cookie" not in backend.headers


def test_the_request_id_is_shared(gate: TestClient, backend: FakeBackend) -> None:
    request_id = uuid4()

    response = gate.get("/api/x", headers={"X-Request-ID": request_id.hex})

    assert backend.headers["X-Request-ID"] == str(request_id)
    assert response.headers["X-Request-ID"] == str(request_id)


def test_responses_pass_unchanged(gate: TestClient, backend: FakeBackend) -> None:
    body = ResponseBody([b"\x1f\x8b", b"not really gzip"])
    backend.answer = lambda: httpx2.Response(
        206,
        headers=[
            ("Content-Encoding", "x-custom"),
            ("Content-Length", "17"),
            ("Set-Cookie", "a=1; Path=/"),
            ("Set-Cookie", "b=2; Path=/"),
            ("X-Frame-Options", "SAMEORIGIN"),
            ("X-Request-ID", "backend"),
            ("Connection", "X-Hop"),
            ("X-Hop", "1"),
            ("Keep-Alive", "timeout=5"),
        ],
        stream=body,
    )

    response = gate.get("/api/x")

    assert response.status_code == 206
    assert response.content == b"\x1f\x8bnot really gzip"
    assert response.headers["Content-Encoding"] == "x-custom"
    assert response.headers["Content-Length"] == "17"
    assert response.headers.get_list("Set-Cookie") == ["a=1; Path=/", "b=2; Path=/"]
    assert response.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Request-ID"] != "backend"
    assert not {"connection", "x-hop", "keep-alive"} & set(response.headers)
    assert body.closed


def test_a_backend_that_breaks_off_does_not_look_complete(
    gate: TestClient, backend: FakeBackend
) -> None:
    body = ResponseBody([b"part", httpx2.ReadError("reset")])
    backend.answer = lambda: httpx2.Response(200, stream=body)

    with pytest.raises(httpx2.ReadError):
        gate.get("/api/x")

    assert body.closed


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_bodies_are_streamed_to_the_backend(
    gate: TestClient, backend: FakeBackend, method: str
) -> None:
    response = gate.request(method, "/api/x", content=b"x" * 1000, headers=ORIGIN)

    assert response.json()["size"] == 1000
    assert backend.requests[0].method == method
    assert backend.headers["Content-Length"] == "1000"

    def chunks() -> Iterator[bytes]:
        yield b"a" * 400
        yield b"b" * 600

    assert gate.request(method, "/api/x", content=chunks(), headers=ORIGIN).json()["size"] == 1000
    assert backend.headers["Transfer-Encoding"] == "chunked"


def test_large_bodies_are_refused(gate: TestClient, backend: FakeBackend) -> None:
    def chunks() -> Iterator[bytes]:
        for _ in range(3):
            yield b"x" * 400

    declared = gate.post("/api/x", content=b"x" * 1001, headers=ORIGIN)
    streamed = gate.post("/api/x", content=chunks(), headers=ORIGIN)

    assert declared.status_code == streamed.status_code == 413
    assert declared.json()["type"] == "urn:uye-gate:body-too-large"
    assert backend.requests == []

    # Another site has its own limit.
    headers = {"Host": PRESS, "Origin": f"https://{PRESS}"}
    assert gate.post("/api/x", content=b"x" * 1001, headers=headers).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": "https://evil.example"},
        {"Origin": f"https://{PRESS}", "Sec-Fetch-Site": "same-site"},
        {"Origin": "null"},
        {**ORIGIN, "Sec-Fetch-Site": "cross-site"},
    ],
)
def test_foreign_origins_cannot_change_state(
    signed_in: TestClient, backend: FakeBackend, headers: dict[str, str]
) -> None:
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        response = signed_in.request(method, "/api/x", headers=headers)
        assert response.status_code == 403
        assert response.json()["type"] == "urn:uye-gate:cross-origin"
    assert backend.requests == []


@pytest.mark.parametrize(
    "path",
    [
        "/api/%2e%2e/metrics",
        "/api/..%2fmetrics",
        "/api/a/%2e/b",
        "/api/%5c..%5cmetrics",
        "/api/a%00b",
        "/api/a%0ab",
    ],
)
def test_paths_cannot_leave_the_api(gate: TestClient, backend: FakeBackend, path: str) -> None:
    assert gate.get(path).status_code in {400, 404}
    assert backend.requests == []


def test_other_paths_are_not_proxied(gate: TestClient, backend: FakeBackend) -> None:
    for path in ("/", "/words", "/apiary", "/v1/api/x"):
        assert gate.get(path).status_code == 404
    assert gate.request("TRACE", "/api/x").status_code == 405
    assert backend.requests == []


def test_a_token_is_renewed_before_it_expires(
    gate: TestClient, realm: FakeRealm, backend: FakeBackend
) -> None:
    realm.access_lifespan = 10
    log_in(gate, realm)

    realm.access_lifespan = 300
    for _ in range(3):
        assert gate.get("/api/x").status_code == 200
        assert backend.headers["Authorization"] == "Bearer access-2"


def test_an_ended_keycloak_session_continues_anonymously(
    gate: TestClient, realm: FakeRealm, backend: FakeBackend, store: FakeStore
) -> None:
    realm.access_lifespan = 10
    log_in(gate, realm)
    realm.ended.add("session-1")

    response = gate.get("/api/x")

    assert response.status_code == 200
    assert "Authorization" not in backend.headers
    assert response.headers["Set-Cookie"].startswith(f'{SESSION}=""; HttpOnly; Max-Age=0')
    assert store.rows == {}


@pytest.mark.parametrize("failure", ["down", "500", "secret", "json"])
def test_an_outage_is_not_a_logout(
    gate: TestClient, realm: FakeRealm, backend: FakeBackend, store: FakeStore, failure: str
) -> None:
    realm.access_lifespan = 1
    log_in(gate, realm)
    match failure:
        case "down":
            realm.down = True
        case "500":
            realm.status = 500
        case "json":
            realm.status = 200
        case _:
            realm.secrets["lexikon"] = "changed"

    response = gate.get("/api/x")

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json()["type"] == "urn:uye-gate:identity-unavailable"
    assert "Set-Cookie" not in response.headers
    assert backend.requests == []
    assert len(store.rows) == 1

    realm.down, realm.status, realm.secrets["lexikon"] = False, None, "lexikon-secret"
    assert gate.get("/api/x").status_code == 200
    assert backend.headers["Authorization"] == "Bearer access-2"


def test_a_database_outage_is_reported(
    signed_in: TestClient, backend: FakeBackend, store: FakeStore
) -> None:
    store.down = True

    response = signed_in.get("/api/x")

    assert response.status_code == 503
    assert response.json()["type"] == "urn:uye-gate:sessions-unavailable"
    assert backend.requests == []


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (httpx2.ConnectError("refused"), 502),
        (httpx2.ConnectTimeout("slow"), 502),
        (httpx2.RemoteProtocolError("closed"), 502),
        (httpx2.ReadTimeout("slow"), 504),
    ],
)
def test_backend_failures(
    gate: TestClient, backend: FakeBackend, error: Exception, status: int
) -> None:
    def fail() -> httpx2.Response:
        raise error

    backend.answer = fail

    response = gate.get("/api/x")

    assert response.status_code == status
    assert str(error) not in response.text


def test_a_client_that_leaves_during_an_upload_is_not_an_error(
    gate: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def stream(_: Request) -> Iterator[bytes]:  # type: ignore[misc]
        yield b"x"
        raise ClientDisconnect

    monkeypatch.setattr(Request, "stream", stream)

    assert gate.post("/api/x", content=b"xx", headers=ORIGIN).status_code == 400
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
