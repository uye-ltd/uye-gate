import hashlib
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final, override

import jwt

# The site: its audience, the role that opens it and, if it wants one, the level of the login.
AUDIENCE: Final[str] = os.environ["AUDIENCE"]
ROLE: Final[str] = os.environ["ROLE"]
LEVEL: Final[str | None] = os.environ.get("LEVEL")
PORT: Final[int] = int(os.environ.get("PORT", "8000"))

ISSUER: Final[str] = "https://auth.uye.rocks/realms/uye"
KEYS: Final[jwt.PyJWKClient] = jwt.PyJWKClient(
    "http://keycloak:8080/realms/uye/protocol/openid-connect/certs"
)


class Backend(BaseHTTPRequestHandler):
    """A site backend: it alone decides about access, from the Keycloak access token."""

    protocol_version = "HTTP/1.1"

    def user(self) -> tuple[int, dict[str, Any]]:
        """Return 401 without a token, 403 without the level or the role, otherwise the claims."""
        header = self.headers.get("Authorization")
        if header is None:
            return 401, {"detail": "anonymous"}
        token = header.removeprefix("Bearer ")
        claims = jwt.decode(
            token,
            KEYS.get_signing_key_from_jwt(token),
            algorithms=["RS256"],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
        allowed = ROLE in claims.get("roles", []) and LEVEL in (None, claims.get("acr"))
        return (200 if allowed else 403), claims

    def body(self) -> bytes:
        """Read a request body of known or unknown length."""
        if self.headers.get("Transfer-Encoding") != "chunked":
            return self.rfile.read(int(self.headers.get("Content-Length", 0)))
        data = b""
        while size := int(self.rfile.readline(), 16):
            data += self.rfile.read(size)
            self.rfile.readline()
        self.rfile.readline()
        return data

    def answer(self) -> None:
        """Describe the request, or stream a slow answer."""
        body = self.body()
        if self.path == "/api/slow":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for part in (b"first", b"last"):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                time.sleep(1.5)
            self.wfile.write(b"0\r\n\r\n")
            return
        status, claims = (200, {}) if self.path in {"/live", "/api/public"} else self.user()
        text = json.dumps(
            {
                "claims": claims,
                "headers": {name.lower(): value for name, value in self.headers.items()},
                "path": self.path,
                "size": len(body),
                "sha256": hashlib.sha256(body).hexdigest(),
            }
        ).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)

    do_GET = do_POST = answer  # noqa: N815 - names required by the base class

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Keep the container log empty."""


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Backend).serve_forever()  # noqa: S104
