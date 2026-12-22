from collections.abc import Mapping
from typing import Final

from fastapi import FastAPI, Request
from starlette.exceptions import HTTPException
from starlette.responses import Response

from app.core.problems import problem_response
from app.services.errors import (
    BackendTimeoutError,
    BackendUnavailableError,
    BodyTooLargeError,
    CrossOriginError,
    InvalidRequestError,
    ServiceError,
    UnavailableError,
    UnknownSiteError,
)


async def http_error(request: Request, exc: Exception) -> Response:
    """Render an HTTP exception as a problem response."""
    if not isinstance(exc, HTTPException):
        raise TypeError("Expected HTTPException")
    return problem_response(
        exc.status_code,
        detail=exc.detail,
        instance=request.url.path,
        headers=exc.headers,
    )


# Tells a client that the gate answered, not the backend.
PROBLEM_TYPE: Final[str] = "urn:uye-gate:{kind}"

RETRY_AFTER: Final[str] = "5"

ERROR_STATUS: Final[Mapping[type[ServiceError], int]] = {
    InvalidRequestError: 400,
    CrossOriginError: 403,
    BodyTooLargeError: 413,
    UnknownSiteError: 421,
    BackendUnavailableError: 502,
    UnavailableError: 503,
    BackendTimeoutError: 504,
}


def status_for_error(exc: ServiceError) -> int:
    """Resolve the HTTP status of a service error from the nearest mapped base class."""
    for cls in type(exc).__mro__:
        if cls in ERROR_STATUS:
            return ERROR_STATUS[cls]
    return 500


async def service_error(request: Request, exc: Exception) -> Response:
    """Render a service error as a problem response."""
    if not isinstance(exc, ServiceError):
        raise TypeError("Expected ServiceError")
    return problem_response(
        status_for_error(exc),
        kind=PROBLEM_TYPE.format(kind=exc.kind),
        detail=str(exc),
        instance=request.url.path,
        headers={"Retry-After": RETRY_AFTER} if isinstance(exc, UnavailableError) else None,
    )


def register_error_handlers(application: FastAPI) -> None:
    """Render HTTP and use-case errors as RFC 9457 problem details."""
    application.add_exception_handler(HTTPException, http_error)
    for error_type in ERROR_STATUS:
        application.add_exception_handler(error_type, service_error)
