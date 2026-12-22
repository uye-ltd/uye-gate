from datetime import timedelta
from typing import Final

from starlette.responses import Response

SESSION_COOKIE: Final[str] = "__Host-uye-session"
LOGIN_COOKIE: Final[str] = "__Host-uye-login"
GATE_COOKIES: Final[frozenset[str]] = frozenset({SESSION_COOKIE, LOGIN_COOKIE})


def set_cookie(response: Response, name: str, value: str, max_age: timedelta) -> None:
    """Set a cookie that scripts cannot read and other hosts cannot set or receive."""
    response.set_cookie(
        name,
        value,
        max_age=int(max_age.total_seconds()),
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )


def clear_cookie(response: Response, name: str) -> None:
    """Remove one of the gate's cookies from the browser."""
    set_cookie(response, name, "", timedelta(0))
