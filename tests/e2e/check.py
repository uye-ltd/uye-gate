"""Log in to a real Keycloak through the gate. Usage: check.py <step>, called by run.sh.

`keycloak_client` and `checks` come from the tests of infra-keycloak: they act as the browser on
Keycloak's own pages and as its administrator.
"""

import hashlib
import http.client
import json
import os
import secrets
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Final, Self
from urllib.parse import parse_qs, urlsplit

from checks import (  # type: ignore[import-not-found]
    PASSWORD,
    assign_client_role,
    config,
    create_user,
    expect,
    user_with,
)
from keycloak_client import PUBLIC, Browser  # type: ignore[import-not-found]

HOST: Final[str] = "lexikon.uye.rocks"
ORIGIN: Final[str] = f"https://{HOST}"
PRESS: Final[str] = "press.uye.rocks"
SESSION: Final[str] = "__Host-uye-session"
PORTS: Final[tuple[int, int]] = (int(os.environ["GATE_PORT"]), int(os.environ["GATE_SECOND_PORT"]))
STATE: Final[Path] = Path(os.environ["E2E_STATE"])
READER: Final[str] = "gate-reader@example.com"

type Answer = tuple[int, http.client.HTTPMessage, bytes]


class Client:
    """A browser on one site, behind the edge; `beside` is another site in the same browser."""

    def __init__(
        self,
        cookies: dict[str, str] | None = None,
        host: str = HOST,
        beside: Self | None = None,
    ) -> None:
        self.cookies = dict(cookies or {})
        self.host = host
        self.origin = f"https://{host}"
        self.browser: Any = beside.browser if beside else Browser()

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        port: int = PORTS[0],
        **headers: str,
    ) -> Answer:
        """Send a request as infra-edge would, and keep the cookies of the answer."""
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        sent = {
            "Host": self.host,
            "X-Forwarded-For": "192.0.2.10",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": self.host,
            **{name.replace("_", "-"): value for name, value in headers.items()},
        }
        if self.cookies:
            sent["Cookie"] = "; ".join(f"{name}={value}" for name, value in self.cookies.items())
        connection.request(method, path, body, sent)
        response = connection.getresponse()
        answer = response.status, response.headers, response.read()
        connection.close()
        for line in response.headers.get_all("Set-Cookie") or []:
            name, _, rest = line.partition("=")
            if "Max-Age=0" in line:
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = rest.split(";")[0]
        return answer

    def start(self, next_path: str = "/") -> str:
        """Begin a login and return the address of Keycloak's page."""
        location = self.request("GET", f"/auth/login?next={next_path}")[1]["Location"]
        assert location.startswith(f"{PUBLIC}/realms/uye/protocol/openid-connect/auth?")
        return location

    def open(self, location: str, user: str, code: Callable[[], str] | None = None) -> list[str]:
        """Log in at Keycloak and return the forms that it showed."""
        self.browser.redirect_uri = f"{self.origin}/auth/callback"
        self.browser.code = None
        shown = []
        self.browser.open(location)
        if "kc-form-login" in self.browser.forms:
            shown.append("password")
            self.browser.password(user, PASSWORD)
        if code is not None and "kc-otp-login-form" in self.browser.forms:
            shown.append("code")
            self.browser.submit("kc-otp-login-form", otp=code())
        return shown

    def finish(self) -> Answer:
        """Return to the gate with the code and give its answer."""
        assert self.browser.url.startswith(f"{self.origin}/auth/callback?"), self.browser.shown()
        remember("code", self.browser.code)
        answer = self.request("GET", self.browser.url.removeprefix(self.origin))
        remember("session", self.cookies.get(SESSION, ""))
        return answer

    def login(self, next_path: str = "/") -> Answer:
        """Walk through the login and return the answer of the callback."""
        self.open(self.start(next_path), READER)
        return self.finish()

    def whoami(self, port: int = PORTS[0]) -> tuple[int, dict[str, Any]]:
        """Ask the backend who it sees."""
        status, _, body = self.request("GET", "/api/whoami", port=port)
        answer = json.loads(body)
        if "authorization" in answer.get("headers", {}):
            remember("token", answer["headers"]["authorization"].removeprefix("Bearer "))
        return status, answer


def remember(kind: str, value: str) -> None:
    """Keep a secret for the search in logs and in the database."""
    if value:
        with (STATE / "secrets").open("a", encoding="utf-8") as stream:
            stream.write(f"{kind} {value}\n")


def save(client: Client) -> None:
    (STATE / "cookies.json").write_text(json.dumps(client.cookies), encoding="utf-8")


def restore() -> Client:
    return Client(json.loads((STATE / "cookies.json").read_text(encoding="utf-8")))


def login() -> None:
    client = Client()
    status, answer = client.whoami()
    expect(
        status == 401 and "authorization" not in answer["headers"],
        "anonymous request arrives without a token",
    )

    create_user("uye", READER)
    status, headers, _ = client.login("/words?page=2")
    expect(
        status == 303 and headers["Location"] == "/words?page=2",
        "login returns to the requested page",
    )
    status, answer = client.whoami()
    claims = answer["claims"]
    expect(status == 403, "the backend refuses a user without the role")
    expect(
        claims["aud"] == "lexikon-api" and claims["email"] == READER and claims["email_verified"],
        "the backend verifies the token: issuer, audience, verified email",
    )
    expect(
        answer["headers"]["host"] == HOST and "cookie" not in answer["headers"],
        "public host, no gate cookie at the backend",
    )
    headers = client.request("GET", "/api/whoami")[1]
    expect(
        all(len(headers.get_all(name) or []) == 1 for name in ("Date", "Server")),
        "the gate adds no second Date or Server header",
    )

    assign_client_role("uye", READER, "lexikon", "access")
    expect(client.login()[0] == 303, "a second login needs no password")
    status, answer = client.whoami()
    expect(
        status == 200 and answer["claims"]["roles"] == ["access"],
        "with the role the backend answers",
    )

    status, _, _ = client.request("POST", "/api/whoami", b"{}", Origin="https://press.uye.rocks")
    expect(status == 403, "a foreign Origin is refused")
    forged = client.request(
        "GET", "/api/whoami", Authorization="Bearer x", X_Forwarded_User="admin"
    )
    sent = json.loads(forged[2])["headers"]
    expect(
        forged[0] == 200
        and "x-forwarded-user" not in sent
        and sent["x-forwarded-for"] == "192.0.2.10",
        "forged identity headers do not arrive, the client address does",
    )
    save(client)


def register() -> None:
    """`/auth/register` opens the registration page when the realm allows it."""
    client = Client()
    config("PUT", "uye", {"registrationAllowed": True})
    client.browser.open(client.request("GET", "/auth/register?next=/words")[1]["Location"])
    expect("kc-register-form" in client.browser.forms, "Keycloak shows the registration page")
    config("PUT", "uye", {"registrationAllowed": False})
    client.browser.open(client.request("GET", "/auth/register")[1]["Location"])
    expect(
        client.browser.status == 400 and not client.browser.forms,
        "while registration is closed, Keycloak refuses",
    )


def streaming() -> None:
    client = restore()
    cover = secrets.token_bytes(25 * 1024 * 1024)
    status, _, body = client.request("POST", "/api/whoami", cover, Origin=ORIGIN)
    expect(status == 200 and json.loads(body)["size"] == len(cover), "a 25 MiB upload passes")
    status, _, _ = client.request(
        "POST", "/api/whoami", b"", Origin=ORIGIN, Content_Length=str(40 * 1024 * 1024)
    )
    expect(status == 413, "a body above the limit is refused before it is read")

    connection = http.client.HTTPConnection("127.0.0.1", PORTS[0], timeout=30)
    started = time.monotonic()
    connection.request("GET", "/api/slow", headers={"Host": HOST})
    response = connection.getresponse()
    first, elapsed = response.read(5), time.monotonic() - started
    expect(
        first == b"first" and elapsed < 1.4 and response.read() == b"last",
        "answers are streamed, not buffered",
    )
    connection.close()


def refresh() -> None:
    """Every request more than a second after the last renewal needs a new token."""
    config(
        "PUT",
        "uye",
        {"accessTokenLifespan": 31, "revokeRefreshToken": True, "refreshTokenMaxReuse": 0},
    )
    client = Client()
    client.login()
    tokens = set()
    with ThreadPoolExecutor(40) as pool:
        for _ in range(6):
            time.sleep(1.5)
            jobs = [pool.submit(Client(client.cookies).whoami, PORTS[n % 2]) for n in range(80)]
            answers = [job.result() for job in jobs]
            assert {status for status, _ in answers} == {200}, [status for status, _ in answers]
            seen = {answer["headers"]["authorization"] for _, answer in answers}
            assert len(seen) <= 2, f"{len(seen)} different tokens in one burst"
            tokens |= seen
    expect(
        len(tokens) >= 6,
        f"480 parallel requests on two gate processes survived {len(tokens) - 1} token renewals"
        " with refresh token rotation",
    )
    save(client)


def second_site() -> None:
    """Tokens live for 31 seconds since `refresh`, so the gate renews them all the time."""
    lexikon = restore()
    expect(lexikon.whoami()[0] == 200, "a session from before the second site still works")
    expect(
        Client(lexikon.cookies, PRESS).whoami()[0] == 401, "its cookie opens nothing on the other"
    )

    name = "press-admin@example.com"
    user, factors = user_with(name, "totp")
    reader = Client()
    reader.open(reader.start(), name, factors["totp"].code)
    expect(reader.finish()[0] == 303 and reader.whoami()[0] == 403, "the admin signs in to Lexikon")
    admin = Client(host=PRESS, beside=reader)
    location = admin.start("/admin")
    query = parse_qs(urlsplit(location).query)
    expect(
        (query["client_id"], query["acr_values"]) == (["uyepress"], ["2"]),
        "uyepress has its own client and asks for level 2",
    )
    shown = admin.open(location, name, factors["totp"].code)
    status, headers, _ = admin.finish()
    expect(
        shown == ["code"] and status == 303 and headers["Location"] == "/admin",
        "the session of Lexikon needs only the second factor",
    )
    status, answer = admin.whoami()
    claims, sent = answer["claims"], answer["headers"]
    expect(
        status == 403 and (claims["aud"], claims["acr"]) == ("uyepress-api", "2"),
        "the token names the backend and level 2; without the role it answers 403",
    )
    expect(sent["host"] == sent["x-forwarded-host"] == PRESS, "the backend sees its own host name")
    assign_client_role("uye", name, "uyepress", "admin")
    time.sleep(1.5)
    status, answer = admin.whoami()
    expect(
        status == 200
        and answer["headers"]["authorization"] != sent["authorization"]
        and answer["claims"]["acr"] == "2",
        "a renewed token brings the new role and keeps the level",
    )
    expect(reader.whoami()[1]["claims"]["acr"] == "1", "Lexikon goes on at level 1")

    cover = secrets.token_bytes(25 * 1024 * 1024)
    status, _, body = admin.request("POST", "/api/covers", cover, Origin=admin.origin)
    received = json.loads(body)
    expect(
        (status, received["size"]) == (200, len(cover))
        and received["sha256"] == hashlib.sha256(cover).hexdigest(),
        "a 25 MiB cover arrives unchanged",
    )
    status, _, _ = admin.request("POST", "/api/covers", b"{}", Origin=ORIGIN)
    expect(status == 403, "a page of Lexikon cannot write to uyepress")

    expect(
        admin.request("POST", "/auth/logout", Origin=admin.origin)[0] == 204
        and reader.whoami()[0] == 401,
        "a logout from uyepress ends the session of Lexikon as well",
    )
    expect(lexikon.whoami()[0] == 200, "another user stays signed in")

    other = "press-other@example.com"
    user, factors = user_with(other, "totp")
    admin = Client(host=PRESS)
    shown = admin.open(admin.start(), other, factors["totp"].code)
    expect(
        shown == ["password", "code"] and admin.finish()[0] == 303 and admin.whoami()[0] == 403,
        "a new login asks for password and code",
    )
    config("POST", f"uye/users/{user}/logout")
    expect(admin.whoami()[0] == 401, "a logout in Keycloak ends the session of uyepress at once")


def level() -> None:
    """Keycloak lets nobody through below level 2. Take that away: the gate still refuses."""
    name = "press-password@example.com"
    user_with(name)
    client = Client(host=PRESS)
    shown = client.open(client.start(), name)
    expect(
        shown == ["password"] and client.browser.code is None and not client.browser.forms,
        "Keycloak refuses an account without a second factor",
    )

    settings = config("GET", "uye/clients?clientId=uyepress")[0]
    path = f"uye/clients/{settings['id']}"
    minimum = settings["attributes"]["minimum.acr.value"]
    settings["attributes"]["minimum.acr.value"] = ""
    config("PUT", path, settings)
    scopes = config("GET", f"{path}/default-client-scopes")
    scope = next(scope["id"] for scope in scopes if scope["name"] == "acr")

    def refused(message: str) -> None:
        client = Client(host=PRESS)
        client.open(client.start().replace("acr_values=2", "acr_values=1"), name)
        status, headers, _ = client.finish()
        expect(
            status == 303
            and headers["Location"] == "/?login_error=failed"
            and SESSION not in client.cookies
            and client.whoami()[0] == 401,
            message,
        )

    refused("a login with a changed address comes back at level 1 and opens no session")
    config("DELETE", f"{path}/default-client-scopes/{scope}")
    refused("nor does a login without the claim acr")
    config("PUT", f"{path}/default-client-scopes/{scope}")
    settings["attributes"]["minimum.acr.value"] = minimum
    config("PUT", path, settings)


def outage_begins() -> None:
    client = restore()
    expect(client.whoami()[0] == 200, "right after Keycloak stops, the last token still works")
    time.sleep(31)
    status, headers, body = client.request("GET", "/api/whoami")
    expect(
        status == 503
        and headers["Retry-After"]
        and json.loads(body)["type"] == "urn:uye-gate:identity-unavailable",
        "then a signed-in user gets 503 instead of a logout",
    )
    expect("Set-Cookie" not in headers, "the session cookie stays")
    expect(Client().request("GET", "/api/public")[0] == 200, "anonymous requests still work")


def outage_ends() -> None:
    expect(restore().whoami()[0] == 200, "after Keycloak returns, the same session works")


def logouts() -> None:
    config("PUT", "uye", {"accessTokenLifespan": 300})
    first, second = Client(), Client()
    first.login()
    second.login()
    user = config.user_id("uye", READER)

    def keycloak_sessions() -> int:
        return len(config("GET", f"uye/users/{user}/sessions"))

    before = keycloak_sessions()
    old = dict(first.cookies)
    expect(
        first.request("POST", "/auth/logout", Origin=ORIGIN)[0] == 204
        and SESSION not in first.cookies,
        "logout clears the cookie",
    )
    expect(Client(old).whoami()[0] == 401, "the old cookie is worthless")
    expect(keycloak_sessions() == before - 1, "logout ends the Keycloak session too")
    first.browser.code = None
    first.browser.open(first.request("GET", "/auth/login")[1]["Location"])
    expect(
        first.browser.code is None and "kc-form-login" in first.browser.forms,
        "the next login asks for the password",
    )

    expect(second.whoami()[0] == 200, "another browser of the user stays signed in")
    config("POST", f"uye/users/{user}/logout")
    status, headers, _ = second.request("GET", "/api/whoami")
    expect(
        status == 401 and "Max-Age=0" in headers["Set-Cookie"],
        "a logout in Keycloak ends the session at once, through the back channel",
    )
    # run.sh searches the stored row for secrets.
    expect(second.login()[0] == 303, "and the user can sign in again")


if __name__ == "__main__":
    globals()[sys.argv[1].replace("-", "_")]()
