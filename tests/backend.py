import json
from collections.abc import AsyncIterator, Callable
from typing import override

import httpx2


class ResponseBody(httpx2.AsyncByteStream):
    """A body that arrives in parts and remembers whether it was closed."""

    def __init__(self, parts: list[bytes | Exception]) -> None:
        self.parts = parts
        self.closed = False

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self.parts:
            if isinstance(part, Exception):
                raise part
            yield part

    @override
    async def aclose(self) -> None:
        self.closed = True


class FakeBackend(httpx2.AsyncBaseTransport):
    """Record what the gate sends and answer with a description of it."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.bodies: list[bytes] = []
        self.answer: Callable[[], httpx2.Response] | None = None

    @property
    def headers(self) -> httpx2.Headers:
        """Return the headers of the last request."""
        return self.requests[-1].headers

    @override
    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        assert isinstance(request.stream, httpx2.AsyncByteStream)
        body = b"".join([part async for part in request.stream])
        self.requests.append(request)
        self.bodies.append(body)
        if self.answer is not None:
            return self.answer()
        text = json.dumps({"path": request.url.raw_path.decode(), "size": len(body)})
        return httpx2.Response(
            200,
            headers={"Content-Type": "application/json", "Content-Length": str(len(text))},
            stream=ResponseBody([text.encode()]),
        )
