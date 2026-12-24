import re
from urllib.parse import parse_qs, parse_qsl, urlsplit

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.services.sessions import digest
from tests.backend import FakeBackend
from tests.conftest import PRESS, log_in
from tests.fakes import FakeStore
from tests.realm import ISSUER, FakeRealm

SESSION = "__Host-uye-session"
LOGIN = "__Host-uye-login"
SAME_ORIGIN = {"Origin": "https://lexikon.example.test", "Sec-Fetch-Site": "same-origin"}


def token_of(client: TestClient, backend: FakeBackend) -> str | None:
    """Return the Authorization header that the backend receives."""
    assert client.get("/api/v1/words").status_code == 200
    return backend.headers.get("Authorization")


def test_login_leads_to_the_public_login_page(gate: TestClient) -> None:
    response = gate.get("/auth/login")

    assert response.status_code == 303
    assert response.headers["Cache-Control"] == "no-store"
    address, _, query = response.headers["Location"].partition("?")
    assert address == f"{ISSUER}/protocol/openid-connect/auth"
    parameters = dict(parse_qsl(query))
    assert parameters["client_id"] == "lexikon"
    assert parameters["redirect_uri"] == "https://lexikon.example.test/auth/callback"
    assert parameters["scope"] == "openid"
    assert parameters["code_challenge_method"] == "S256"
    assert "acr_values" not in parameters
    assert "prompt" not in parameters
    cookie = response.headers["Set-Cookie"]
    assert parameters["state"] not in cookie
    assert parameters["nonce"] not in cookie


def test_every_site_uses_its_own_client(gate: TestClient) -> None:
    response = gate.get("/auth/login", headers={"Host": PRESS})

    parameters = parse_qs(urlsplit(response.headers["Location"]).query)
    assert parameters["client_id"] == ["press"]
    assert parameters["redirect_uri"] == ["https://press.example.test/auth/callback"]
    assert parameters["acr_values"] == ["2"]


def test_registration_is_a_login_that_opens_the_registration_page(
    gate: TestClient, realm: FakeRealm, store: FakeStore
) -> None:
    login, register = (gate.get(f"/auth/{name}") for name in ("login", "register"))

    assert register.status_code == 303
    assert register.headers["Cache-Control"] == "no-store"
    fresh = {"state", "nonce", "code_challenge"}
    before, after = (
        dict(parse_qsl(urlsplit(response.headers["Location"]).query))
        for response in (login, register)
    )
    assert after.pop("prompt") == "create"
    assert before.keys() == after.keys()
    assert all(before[name] != after[name] for name in fresh)
    assert all(before[name] == after[name] for name in before.keys() - fresh)

    response = log_in(gate, realm, "/words?q=a", route="/auth/register")

    assert response.headers["Location"] == "/words?q=a"
    assert list(store.rows) == [digest(gate.cookies[SESSION])]


@pytest.mark.parametrize("acr", [None, "1"])
def test_a_login_below_the_level_of_the_site_opens_no_session(
    gate: TestClient, realm: FakeRealm, store: FakeStore, acr: str | None
) -> None:
    realm.id_claims = {"acr": acr}
    gate.base_url = httpx2.URL(f"https://{PRESS}")

    response = log_in(gate, realm)

    assert response.headers["Location"] == "/?login_error=failed"
    assert SESSION not in gate.cookies
    assert store.rows == {}


def test_two_sites_have_separate_sessions(
    signed_in: TestClient, realm: FakeRealm, store: FakeStore, backend: FakeBackend
) -> None:
    lexikon = signed_in.cookies[SESSION]
    signed_in.cookies.clear()
    realm.id_claims = {"acr": "2"}
    signed_in.base_url = httpx2.URL(f"https://{PRESS}")

    log_in(signed_in, realm)

    assert [row.site for row in store.rows.values()] == ["lexikon", "press"]
    assert token_of(signed_in, backend) == "Bearer access-2"
    headers = {"Host": PRESS, "Cookie": f"{SESSION}={lexikon}"}
    signed_in.cookies.clear()
    assert signed_in.get("/api/x", headers=headers).is_success
    assert "Authorization" not in backend.headers


def test_login_sets_a_strict_cookie_and_opens_next(
    gate: TestClient, realm: FakeRealm, backend: FakeBackend, store: FakeStore
) -> None:
    assert token_of(gate, backend) is None

    response = log_in(gate, realm, "/words?q=a")

    assert response.status_code == 303
    assert response.headers["Location"] == "/words?q=a"
    assert response.headers["Cache-Control"] == "no-store"
    session, login = response.headers.get_list("Set-Cookie")
    assert re.fullmatch(
        rf"{SESSION}=[\w-]{{43}}; HttpOnly; Max-Age=2592000; Path=/; SameSite=lax; Secure", session
    )
    assert login.startswith(f'{LOGIN}=""; HttpOnly; Max-Age=0')
    assert list(store.rows) == [digest(gate.cookies[SESSION])]
    assert token_of(gate, backend) == "Bearer access-1"


@pytest.mark.parametrize("route", ["/auth/login", "/auth/register"])
@pytest.mark.parametrize("target", ["//evil.example", "/%5Cevil.example", "https://evil.example"])
def test_open_redirects_are_refused(
    gate: TestClient, realm: FakeRealm, target: str, route: str
) -> None:
    assert log_in(gate, realm, target, route).headers["Location"] == "/"


def test_a_new_login_replaces_the_session(
    signed_in: TestClient, realm: FakeRealm, store: FakeStore
) -> None:
    first = signed_in.cookies[SESSION]

    log_in(signed_in, realm)

    assert signed_in.cookies[SESSION] != first
    assert list(store.rows) == [digest(signed_in.cookies[SESSION])]


def test_a_callback_needs_the_browser_that_started_the_login(
    gate: TestClient, realm: FakeRealm, store: FakeStore
) -> None:
    parameters = realm.authorize(gate.get("/auth/login").headers["Location"])
    gate.cookies.clear()

    response = gate.get("/auth/callback", params=parameters)

    assert response.headers["Location"] == "/?login_error=expired"
    assert store.rows == {}


@pytest.mark.parametrize("state", ["wrong", "", "ü"])
def test_a_wrong_state_is_refused(
    gate: TestClient, realm: FakeRealm, store: FakeStore, state: str
) -> None:
    parameters = realm.authorize(gate.get("/auth/login").headers["Location"])

    response = gate.get("/auth/callback", params={**parameters, "state": state})

    assert response.headers["Location"] == "/?login_error=expired"
    assert store.rows == {}


def test_an_attempt_is_valid_for_one_site(gate: TestClient, realm: FakeRealm) -> None:
    parameters = realm.authorize(gate.get("/auth/login").headers["Location"])

    headers = {"Host": PRESS, "Cookie": f"{LOGIN}={gate.cookies[LOGIN]}"}
    response = gate.get("/auth/callback", params=parameters, headers=headers)

    assert response.headers["Location"] == "/?login_error=expired"


def test_a_repeated_callback_keeps_a_working_session(
    signed_in: TestClient, realm: FakeRealm, store: FakeStore
) -> None:
    response = signed_in.get("/auth/callback", params={"code": "used", "state": "old"})
    assert response.headers["Location"] == "/"

    store.down = True
    response = signed_in.get("/auth/callback", params={"code": "used", "state": "old"})
    assert response.headers["Location"] == "/?login_error=unavailable"


@pytest.mark.parametrize(
    ("parameters", "error"),
    [
        ({"error": "access_denied"}, "denied"),
        ({"error": "temporarily_unavailable", "error_description": "<b>"}, "failed"),
        ({}, "failed"),
        ({"code": "invented"}, "failed"),
        ({"code": "invented", "iss": "https://evil.example"}, "failed"),
    ],
)
def test_login_errors_return_to_the_site(
    gate: TestClient, realm: FakeRealm, parameters: dict[str, str], error: str
) -> None:
    state = realm.authorize(gate.get("/auth/login").headers["Location"])["state"]

    response = gate.get("/auth/callback", params={"state": state, **parameters})

    assert response.status_code == 303
    assert response.headers["Location"] == f"/?login_error={error}"
    assert response.headers["Set-Cookie"].startswith(f'{LOGIN}=""')


def test_a_code_from_another_issuer_is_not_redeemed(gate: TestClient, realm: FakeRealm) -> None:
    parameters = realm.authorize(gate.get("/auth/login").headers["Location"])

    response = gate.get("/auth/callback", params={**parameters, "iss": "https://evil.example"})

    assert response.headers["Location"] == "/?login_error=failed"
    assert realm.requests == []


def test_a_login_during_an_outage(gate: TestClient, realm: FakeRealm, store: FakeStore) -> None:
    location = gate.get("/auth/login").headers["Location"]
    parameters = realm.authorize(location)
    realm.down = True

    response = gate.get("/auth/callback", params=parameters)

    assert response.headers["Location"] == "/?login_error=unavailable"
    assert store.rows == {}


def test_logout_ends_the_session_here_and_in_keycloak(
    signed_in: TestClient, realm: FakeRealm, store: FakeStore, backend: FakeBackend
) -> None:
    response = signed_in.post("/auth/logout", headers=SAME_ORIGIN)

    assert response.status_code == 204
    assert response.headers["Set-Cookie"].startswith(f'{SESSION}=""; HttpOnly; Max-Age=0')
    assert realm.ended == {"session-1"}
    assert store.rows == {}
    assert token_of(signed_in, backend) is None
    assert signed_in.post("/auth/logout", headers=SAME_ORIGIN).status_code == 204


def test_logout_works_while_keycloak_is_down(
    signed_in: TestClient, realm: FakeRealm, store: FakeStore
) -> None:
    realm.down = True

    assert signed_in.post("/auth/logout", headers=SAME_ORIGIN).status_code == 204
    assert store.rows == {}


def test_logout_needs_the_site_itself(signed_in: TestClient, store: FakeStore) -> None:
    assert signed_in.get("/auth/logout").status_code == 405
    foreign = {"Origin": "https://press.example.test", "Sec-Fetch-Site": "same-site"}
    assert signed_in.post("/auth/logout", headers=foreign).status_code == 403
    assert signed_in.post("/auth/logout").status_code == 403
    assert len(store.rows) == 1


def test_logout_reports_a_database_outage(signed_in: TestClient, store: FakeStore) -> None:
    store.down = True

    response = signed_in.post("/auth/logout", headers=SAME_ORIGIN)

    assert response.status_code == 503
    assert "Set-Cookie" not in response.headers


@pytest.mark.parametrize(
    "path", ["/auth/login", "/auth/register", "/auth/callback", "/api/v1/words"]
)
@pytest.mark.parametrize(
    "host",
    [
        "other.example.test",
        "lexikon.example.test.evil.example",
        "lexikon.example.test:8443",
        "lexikon.example.test.",
        "sub.lexikon.example.test",
        "localhost",
    ],
)
def test_unknown_hosts_are_refused(
    gate: TestClient, backend: FakeBackend, host: str, path: str
) -> None:
    response = gate.get(path, headers={"Host": host})

    assert response.status_code == 421
    assert response.json()["type"] == "urn:uye-gate:unknown-site"
    assert backend.requests == []


def test_a_gate_without_sites_serves_only_probes(client: TestClient) -> None:
    assert client.get("/api/v1/words").status_code == 421
    assert client.get("/auth/login").status_code == 421
    assert client.post("/internal/backchannel-logout").status_code == 421
    assert client.get("/live").status_code == 200
