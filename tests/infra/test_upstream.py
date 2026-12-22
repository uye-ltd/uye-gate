import httpx2

from app.infra.upstream import Upstream, UpstreamRequest, create_transport
from tests.backend import FakeBackend
from tests.conftest import make_site


async def test_requests_wait_no_longer_than_the_site_allows() -> None:
    backend = FakeBackend()

    await Upstream(backend).send(make_site(), UpstreamRequest("GET", b"/api/x?a=%2F", [], None))

    request = backend.requests[0]
    assert str(request.url) == "http://lexikon-api:8000/api/x?a=%2F"
    assert request.extensions["timeout"] == {"connect": 5.0, "read": 5.0, "write": 5.0, "pool": 5.0}


async def test_the_pool_closes() -> None:
    transport = create_transport()
    assert isinstance(transport, httpx2.AsyncHTTPTransport)
    await Upstream(transport).close()
