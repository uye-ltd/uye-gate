from typing import ClassVar, override


class ServiceError(Exception):
    """Base class for expected use-case failures rendered by HTTP handlers."""

    kind: ClassVar[str] = "error"
    message: ClassVar[str] = "The request failed"

    @override
    def __str__(self) -> str:
        """Return the fixed text that is safe to show to clients."""
        return self.message


class InvalidRequestError(ServiceError):
    """The request is malformed."""

    kind = "invalid-request"
    message = "The request path is not acceptable"


class CrossOriginError(ServiceError):
    """A state-changing request did not come from the site itself."""

    kind = "cross-origin"
    message = "Cross-origin request rejected"


class UnknownSiteError(ServiceError):
    """The host name belongs to no configured site."""

    kind = "unknown-site"
    message = "This host is not served here"


class BodyTooLargeError(ServiceError):
    """The request body exceeds the limit of the site."""

    kind = "body-too-large"
    message = "The request body is too large"


class UnavailableError(ServiceError):
    """Something the gate needs does not respond; the request may be repeated."""


class IdentityUnavailableError(UnavailableError):
    """Keycloak did not renew the tokens of a session, which stays valid."""

    kind = "identity-unavailable"
    message = "The login service is temporarily unavailable"


class SessionsUnavailableError(UnavailableError):
    """The session database does not respond."""

    kind = "sessions-unavailable"
    message = "Sessions are temporarily unavailable"


class BackendUnavailableError(ServiceError):
    """The backend of the site cannot be reached."""

    kind = "backend-unavailable"
    message = "The backend is unavailable"


class BackendTimeoutError(ServiceError):
    """The backend of the site did not answer in time."""

    kind = "backend-timeout"
    message = "The backend did not answer in time"


class GrantRefusedError(ServiceError):
    """Keycloak refused a login code or a refresh token."""

    kind = "grant-refused"
    message = "The login service refused the request"


class InvalidTokenError(ServiceError):
    """A token failed validation."""

    kind = "invalid-token"
    message = "The token is not valid"


class InsufficientLevelError(InvalidTokenError):
    """A login did not reach the authentication level that the site asked for."""

    kind = "insufficient-level"
    message = "The login needs a second factor"
