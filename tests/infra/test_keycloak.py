import json
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import jwt
import pytest

from app.config import KeycloakSettings
from app.infra import keycloak
from app.infra.keycloak import Keycloak, create_client
from app.services.errors import (
    GrantRefusedError,
    IdentityUnavailableError,
    InsufficientLevelError,
    InvalidTokenError,
)
from app.services.login import Identity, LoginAttempt, TokenSet
from app.services.sites import Site
from tests.conftest import make_site
from tests.realm import INTERNAL, ISSUER, FakeRealm

SITE = make_site()


@pytest.fixture
async def provider(realm: FakeRealm) -> AsyncIterator[Keycloak]:
    settings = KeycloakSettings(issuer=ISSUER, internal_url=INTERNAL)
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(realm.handle)) as client:
        yield Keycloak(settings, client, ["lexikon", "press"])


async def exchange(
    provider: Keycloak, realm: FakeRealm, site: Site = SITE
) -> tuple[Identity, TokenSet]:
    attempt = LoginAttempt.start(site, "/")
    code = realm.authorize(provider.authorization_url(site, attempt))["code"]
    return await provider.exchange(site, code, attempt)


async def test_exchange_returns_the_identity_and_tokens(
    provider: Keycloak, realm: FakeRealm
) -> None:
    identity, tokens = await exchange(provider, realm)

    assert identity == Identity("user-1", "session-1")
    assert (tokens.access_token, tokens.refresh_token) == ("access-1", "refresh-1")
    assert "access-1" not in repr(tokens)
    assert "refresh-1" not in repr(tokens)


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": "https://evil.example"},
        {"aud": "press"},
        {"aud": "lexikon-api"},
        {"azp": "press"},
        {"nonce": "other"},
        {"nonce": None},
        {"exp": int(time.time()) - 60},
        {"exp": None},
        {"iat": int(time.time()) + 600},
        {"iat": None},
        {"sub": None},
        {"sid": None},
        {"at_hash": "other"},
    ],
)
async def test_wrong_id_tokens_are_refused(
    provider: Keycloak, realm: FakeRealm, claims: dict[str, Any]
) -> None:
    realm.id_claims = claims

    with pytest.raises(InvalidTokenError):
        await exchange(provider, realm)


@pytest.mark.parametrize("acr", [None, "", "0", "1", "22", "2 3", 2, ["2"]])
async def test_a_login_below_the_level_of_the_site_is_refused(
    provider: Keycloak, realm: FakeRealm, acr: object
) -> None:
    realm.id_claims = {"acr": acr}

    with pytest.raises(InsufficientLevelError):
        await exchange(provider, realm, make_site("press", acr_values="2 3"))
    assert (await exchange(provider, realm))[0].subject == "user-1"


async def test_a_login_at_one_of_the_levels_is_accepted(
    provider: Keycloak, realm: FakeRealm
) -> None:
    realm.id_claims = {"acr": "3"}

    identity, _ = await exchange(provider, realm, make_site("press", acr_values="2 3"))

    assert identity == Identity("user-1", "session-1")


async def test_the_id_token_is_linked_to_the_access_token(
    provider: Keycloak, realm: FakeRealm
) -> None:
    realm.id_claims = {"at_hash": half_hash("access-1")}
    assert (await exchange(provider, realm))[0].subject == "user-1"


def half_hash(value: str) -> str:
    """Compute `at_hash` from the full S256 value, independently of the adapter."""
    full = jwt.utils.base64url_decode(keycloak.code_challenge(value))
    return jwt.utils.base64url_encode(full[:16]).decode()


async def test_forged_signatures_are_refused(provider: Keycloak, realm: FakeRealm) -> None:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": "lexikon",
        "iat": now,
        "exp": now + 60,
        "jti": "1",
        "sid": "session-1",
        "events": {"http://schemas.openid.net/event/backchannel-logout": {}},
    }
    assert (await provider.read_logout_token(realm.sign(claims))).session_id == "session-1"

    forged = [
        realm.sign(claims, key="attacker"),
        realm.sign(claims, kid="unknown"),
        jwt.encode(claims, "", algorithm="none", headers={"kid": "key-1"}),
        jwt.encode(claims, "x" * 32, algorithm="HS256", headers={"kid": "key-1"}),
        jwt.encode(claims, "x" * 32, algorithm="HS256"),
        "not a token",
    ]
    for token in forged:
        with pytest.raises(InvalidTokenError):
            await provider.read_logout_token(token)

    # Invented key IDs do not cause one request each.
    assert realm.requests.count("certs") == 1


async def test_a_new_signing_key_is_fetched(
    provider: Keycloak, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    await exchange(provider, realm)
    realm.key_id = "key-2"
    monkeypatch.setattr(keycloak, "KEYS_MIN_AGE", 0.0)

    assert (await exchange(provider, realm))[0].subject == "user-1"
    assert realm.requests.count("certs") == 2


async def test_cached_keys_survive_an_outage(
    provider: Keycloak, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = realm.logout_token()
    await provider.read_logout_token(token)
    monkeypatch.setattr(keycloak, "KEYS_MAX_AGE", -1.0)
    realm.down = True

    assert (await provider.read_logout_token(token)).client_id == "lexikon"


async def test_refresh_refusals_and_outages_differ(provider: Keycloak, realm: FakeRealm) -> None:
    _, tokens = await exchange(provider, realm)
    assert (await provider.refresh(SITE, tokens.refresh_token)).access_token == "access-2"

    with pytest.raises(GrantRefusedError):
        await provider.refresh(SITE, tokens.refresh_token)

    realm.status = 503
    with pytest.raises(IdentityUnavailableError):
        await provider.refresh(SITE, "refresh-2")


@pytest.mark.parametrize("answer", [[], {}, {"access_token": "a"}, "text"])
async def test_strange_answers_count_as_an_outage(answer: object) -> None:
    def respond(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, text=json.dumps(answer))

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        provider = Keycloak(
            KeycloakSettings(issuer=ISSUER, internal_url=INTERNAL), client, ["lexikon"]
        )
        with pytest.raises(IdentityUnavailableError):
            await provider.refresh(SITE, "x")


async def test_an_answer_without_an_id_token_is_refused() -> None:
    def respond(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"access_token": "a"})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        provider = Keycloak(
            KeycloakSettings(issuer=ISSUER, internal_url=INTERNAL), client, ["lexikon"]
        )
        with pytest.raises(InvalidTokenError):
            await provider.exchange(SITE, "x", LoginAttempt.start(SITE, "/"))


@pytest.mark.parametrize("body", ["[]", "not json", '{"error": 5}'])
async def test_errors_without_a_code_count_as_an_outage(body: str) -> None:
    def respond(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(400, text=body)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        provider = Keycloak(
            KeycloakSettings(issuer=ISSUER, internal_url=INTERNAL), client, ["lexikon"]
        )
        with pytest.raises(IdentityUnavailableError):
            await provider.end_session(SITE, "x")


async def test_the_client_shares_no_cookies_and_no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:1")
    seen: list[str | None] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers.get("Cookie"))
        return httpx2.Response(200, headers={"Set-Cookie": "user=1"})

    async with create_client(1.0) as client:
        assert client.trust_env is False
        client._transport = httpx2.MockTransport(respond)
        await client.get("http://keycloak:8080/")
        await client.get("http://keycloak:8080/")

    assert seen == [None, None]
