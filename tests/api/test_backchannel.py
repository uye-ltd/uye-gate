import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.backend import FakeBackend
from tests.fakes import FakeStore
from tests.realm import ISSUER, LOGOUT_EVENT, FakeRealm

URL = "http://uye-gate:8000/internal/backchannel-logout"


def test_keycloak_ends_the_session(
    signed_in: TestClient, realm: FakeRealm, store: FakeStore, backend: FakeBackend
) -> None:
    response = signed_in.post(URL, data={"logout_token": realm.logout_token()})

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert store.rows == {}

    answer = signed_in.get("/api/v1/words")
    assert "Authorization" not in backend.headers
    assert answer.headers["Set-Cookie"].startswith('__Host-uye-session=""; HttpOnly; Max-Age=0')


def test_a_token_without_a_session_ends_all_of_the_user(
    signed_in: TestClient, realm: FakeRealm, store: FakeStore
) -> None:
    other = realm.logout_token(sid=None, sub="user-2")
    assert signed_in.post(URL, data={"logout_token": other}).status_code == 200
    assert len(store.rows) == 1

    assert signed_in.post(URL, data={"logout_token": realm.logout_token(sid=None)}).is_success
    assert store.rows == {}


def test_the_audience_selects_the_site(
    signed_in: TestClient, realm: FakeRealm, store: FakeStore
) -> None:
    assert signed_in.post(URL, data={"logout_token": realm.logout_token(aud="press")}).is_success
    assert len(store.rows) == 1
    token = realm.logout_token(aud=["lexikon"])
    assert signed_in.post(URL, data={"logout_token": token}).is_success
    assert store.rows == {}


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": "https://evil.example"},
        {"aud": "grafana"},
        {"aud": ["lexikon", "press"]},
        {"aud": None},
        {"events": None},
        {"events": {}},
        {"events": LOGOUT_EVENT},
        {"events": {LOGOUT_EVENT: True}},
        {"nonce": "n"},
        {"sub": None, "sid": None},
        {"sub": "", "sid": ""},
        {"iat": None},
        {"jti": None},
        {"exp": 1},
        {"iat": int(time.time()) - 600},
    ],
)
def test_other_tokens_are_refused(
    signed_in: TestClient, realm: FakeRealm, store: FakeStore, changes: dict[str, Any]
) -> None:
    response = signed_in.post(URL, data={"logout_token": realm.logout_token(**changes)})

    assert response.status_code == 400
    assert len(store.rows) == 1


def test_unsigned_and_missing_tokens_are_refused(
    signed_in: TestClient, realm: FakeRealm, store: FakeStore
) -> None:
    header, payload, _ = realm.logout_token().split(".")
    forged = realm.sign({"iss": ISSUER, "aud": "lexikon", "sid": "session-1"}, key="attacker")

    for token in (f"{header}.{payload}.", "x", "", forged):
        assert signed_in.post(URL, data={"logout_token": token}).status_code == 400
    assert signed_in.post(URL).status_code == 400
    token = realm.logout_token()
    assert signed_in.post(URL, data={"logout_token": [token, token]}).status_code == 400
    assert signed_in.post(URL, content=b"x" * 70_000).status_code == 413
    assert len(store.rows) == 1


def test_outages_are_reported_as_such(gate: TestClient, realm: FakeRealm, store: FakeStore) -> None:
    realm.down = True
    assert gate.post(URL, data={"logout_token": realm.logout_token()}).status_code == 503

    realm.down = False
    store.down = True
    assert gate.post(URL, data={"logout_token": realm.logout_token()}).status_code == 503
