import pytest

from app.services.browser import require_same_origin, safe_next
from app.services.errors import CrossOriginError


@pytest.mark.parametrize(
    "value",
    [
        "/",
        "/words",
        "/words?q=a%20b&url=https%3A%2F%2Fexample.com//x",
        "/words#section",
        "/caf%C3%A9",
        "/a%20b",
        "/authors",
    ],
)
def test_paths_within_the_site_are_kept(value: str) -> None:
    assert safe_next(value) == value


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "words",
        "https://evil.example",
        "https:evil.example",
        "javascript:alert(1)",
        "//evil.example",
        "///evil.example",
        "/words//evil.example",
        "/.//evil.example",
        "/\\evil.example",
        "\\\\evil.example",
        "/%5Cevil.example",
        "/%5cevil.example",
        "/%2Fevil.example",
        "/%2f%2fevil.example",
        "/%252Fevil.example",
        "/%25252Fevil.example",
        "/%255Cevil.example",
        "/%2525252525252Fevil.example",
        "/\tevil.example",
        "/\t/evil.example",
        "/\n/evil.example",
        "/%09/evil.example",
        "/%0a%2Fevil.example",
        "/%0D%0ASet-Cookie:x",
        "/%00",
        " /words",
        "/words?q=\r\nx",
        "/\u2028/evil.example",
        "@evil.example",
        "?next=x",
        "/auth/login",
        "/auth/register",
        "/auth",
        "/%61uth/logout",
        "/" + "a" * 3000,
    ],
)
def test_other_targets_lead_home(value: str | None) -> None:
    assert safe_next(value) == "/"


ORIGIN = "https://lexikon.example.test"


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
def test_reading_is_allowed_from_anywhere(method: str) -> None:
    require_same_origin(method, "https://evil.example", "cross-site", ORIGIN)


@pytest.mark.parametrize(
    ("origin", "fetch_site"),
    [(ORIGIN, "same-origin"), (ORIGIN, None), (None, "same-origin")],
)
def test_the_site_may_change_state(origin: str | None, fetch_site: str | None) -> None:
    require_same_origin("POST", origin, fetch_site, ORIGIN)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "PROPFIND"])
@pytest.mark.parametrize(
    ("origin", "fetch_site"),
    [
        (None, None),
        ("null", None),
        ("https://press.example.test", "same-site"),
        ("https://press.example.test", None),
        ("http://lexikon.example.test", None),
        ("https://lexikon.example.test:8443", None),
        ("https://lexikon.example.test.evil.example", None),
        (ORIGIN, "same-site"),
        (ORIGIN, "cross-site"),
        (None, "none"),
        (None, "cross-site"),
        ("https://evil.example", "same-origin"),
    ],
)
def test_others_may_not_change_state(
    method: str, origin: str | None, fetch_site: str | None
) -> None:
    with pytest.raises(CrossOriginError):
        require_same_origin(method, origin, fetch_site, ORIGIN)
