# services layer

Use cases, transport-independent types, errors, and ports.

- `src/app/services/` holds use cases, transport-independent types, errors, and ports (`Protocol` interfaces). It never imports FastAPI, settings, or database drivers; import-linter enforces it.
- Express a port in service terms, beside the use case that needs it, without driver types: `IdentityProvider` in `login.py`, `SessionStore` in `sessions.py`.
- Expected failures raise a `ServiceError` subclass from `services/errors.py`. Its text is fixed and safe to show. Add a new kind to the [error handlers](../api/index.md) and to the README.
- Every `SessionStore` method is one transaction.
- Test use cases with fakes from `tests/fakes.py`, without FastAPI or a database.
