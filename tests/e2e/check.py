"""Log in to a real Keycloak through the gate. Usage: check.py <step>, called by run.sh.

`keycloak_client` and `checks` come from the tests of infra-keycloak: they act as the browser on
Keycloak's own pages and as its administrator.
"""

import http.client
import json
import os
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Final

from checks import (  # type: ignore[import-not-found]
    PASSWORD,
    assign_client_role,
    config,
    create_user,
    expect,
)
from keycloak_client import PUBLIC, Browser  # type: ignore[import-not-found]

HOST: Final[str] = "lexikon.uye.rocks"
ORIGIN: Final[str] = f"https://{HOST}"
SESSION: Final[str] = "__Host-uye-session"
PORTS: Final[tuple[int, int]] = (int(os.environ["GATE_PORT"]), int(os.environ["GATE_SECOND_PORT"]))
STATE: Final[Path] = Path(os.environ["E2E_STATE"])
READER: Final[str] = "gate-reader@example.com"

type Answer = tuple[int, http.client.HTTPMessage, bytes]


class Client:
    """A browser on the Lexikon site, behind the edge."""

    def __init__(self, cookies: dict[str, str] | None = None) -> None:
        self.cookies = dict(cookies or {})
        self.browser = Browser()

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
            "Host": HOST,
            "X-Forwarded-For": "192.0.2.10",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": HOST,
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

    def login(self, next_path: str = "/") -> Answer:
        """Walk through the login and return the answer of the callback."""
        location = self.request("GET", f"/auth/login?next={next_path}")[1]["Location"]
        assert location.startswith(f"{PUBLIC}/realms/uye/protocol/openid-connect/auth?")
        self.browser.redirect_uri = f"{ORIGIN}/auth/callback"
        self.browser.code = None
        self.browser.open(location)
        if self.browser.code is None:
            self.browser.password(READER, PASSWORD)
        assert self.browser.url.startswith(f"{ORIGIN}/auth/callback?"), self.browser.shown()
        remember("code", self.browser.code)
        answer = self.request("GET", self.browser.url.removeprefix(ORIGIN))
        remember("session", self.cookies.get(SESSION, ""))
        return answer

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
