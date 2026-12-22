import re
from typing import Final
from urllib.parse import unquote

from app.services.errors import CrossOriginError

SAFE_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})
HOME: Final[str] = "/"

MAX_NEXT_LENGTH: Final[int] = 2048

# A value still encoded after this many rounds is not a link that a site produces.
MAX_DECODING_ROUNDS: Final[int] = 5

# Browsers read a backslash as a slash and drop control characters.
FORBIDDEN: Final[re.Pattern[str]] = re.compile(r"[\\\x00-\x20\x7f-\xa0\u2028\u2029]")

# A decoded path may contain spaces.
FORBIDDEN_DECODED: Final[re.Pattern[str]] = re.compile(r"[\\\x00-\x1f\x7f]")


def safe_next(value: str | None) -> str:
    """Return a path within the site to open after login; anything doubtful becomes `/`."""
    if not value or len(value) > MAX_NEXT_LENGTH or FORBIDDEN.search(value):
        return HOME

    # An encoded space or URL in the query is ordinary, so only the path is decoded.
    path = re.split(r"[?#]", value, maxsplit=1)[0]
    for _ in range(MAX_DECODING_ROUNDS):
        if not path.startswith("/") or "//" in path or FORBIDDEN_DECODED.search(path):
            return HOME
        decoded = unquote(path)
        if decoded == path:
            # The gate's own routes would start the login again.
            return HOME if f"{path}/".startswith("/auth/") else value
        path = decoded
    return HOME


def require_same_origin(
    method: str,
    origin: str | None,
    fetch_site: str | None,
    expected: str,
) -> None:
    """Refuse a state-changing request unless a page of the site itself sent it."""
    if method in SAFE_METHODS:
        return
    if origin is None and fetch_site is None:
        raise CrossOriginError
    if origin not in (None, expected) or fetch_site not in (None, "same-origin"):
        raise CrossOriginError
