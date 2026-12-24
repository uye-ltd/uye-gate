# Architecture and layer boundaries

```text
browser ── infra-edge ──┬── /auth/*  uye-gate ── Keycloak (tokens, keys, logout)
                        └── /api/*   uye-gate ── backend of the site
                                        └── PostgreSQL (sessions)
```

## Layers

| Layer | Location | Responsibility |
| --- | --- | --- |
| Services | `app/services/` | `login.py` (attempt, identity, provider port), `sessions.py` (session lifecycle, store port), `browser.py` (`next`, same-origin rule), `sites.py`, `errors.py` |
| HTTP interface | `app/api/` | `auth.py`, `proxy.py`, `backchannel.py`, `health.py`, cookies, error mapping |
| Infrastructure | `app/infra/` | `keycloak.py`, `upstream.py`, `crypto.py`, `storage/sessions.py` |
| Composition | `app/main.py`, `app/bootstrap.py`, `app/container.py`, `app/worker.py`, `app/api/dependencies/` | Lifespan, wiring, cleanup of expired sessions |
| Configuration | `app/config/` | Typed settings and their validation |
| Operational support | `app/core/` | Logging, ASGI middleware, problem details, metrics, tracing |

Dependencies follow **HTTP → services ← infrastructure**.

### Rules

- A module or package whose name starts with `_` is imported only by modules in the same package and its subpackages.
- Services import no FastAPI, Starlette, Pydantic Settings, storage drivers, or other application layers. Infrastructure imports no HTTP code. Configuration and `app/core/` import no business, HTTP, or infrastructure code (`core` and `config` are the lowest layers).
- A new third-party dependency belongs to the lowest layer that needs it; a storage driver belongs to its backend's extra and is imported lazily so the base install works without it.
- Every package with more than one module has an exhaustive `layers` contract: a new module must be added to it.
- Packages installed only as transitive dependencies are not imported directly.
- Code outside the package imports only the public modules: scripts in `docs/` use `app.config.settings`.

Import-linter checks these boundaries with `uv run poe lint-imports`; contracts are in `pyproject.toml`. Each package with several modules has an exhaustive `layers` contract, so a new module must be added to it; packages installed only transitively cannot be imported directly.

`app.config.Settings` holds defaults in code and reads `APP_*` values from `.env` and the process environment. `create_app()` loads a fresh settings instance unless one is supplied explicitly. During lifespan, it opens the storage manager and the gate (`app/bootstrap.py`) and yields an `AppContainer` with settings, storage and gate as lifespan state, which Starlette copies into each `request.state`. HTTP providers resolve that container from the current `Request`, so two application instances have separate resources. Lifespan closes resources on shutdown, including after a failed startup. FastAPI `dependency_overrides` remain available to tests and are never changed by startup code.

## Login

1. `/auth/login` creates `state`, `nonce` and a PKCE verifier and puts them with `next` into an encrypted cookie. Nothing is stored on the server before a login succeeds. `/auth/register` does the same and adds `prompt=create`, which opens Keycloak's registration page (Keycloak 26.1 or newer). While registration is closed Keycloak answers with an error page.
2. `/auth/callback` opens the cookie, compares site, `state` and `iss`, redeems the code and validates the ID token, including the level when the site asks for one. It replaces an older session of the browser.
3. The session ID is random; only its hash is stored. The session ends after `APP_SESSION__LIFETIME` or with the refresh token, whichever is earlier.

The gate derives Keycloak's endpoints from the realm URL instead of reading the discovery document. It therefore starts without Keycloak.

## Access token of a request

1. Without a session cookie nothing is looked up.
2. A token that is valid for more than `APP_SESSION__REFRESH_LEEWAY` is used as it is.
3. Otherwise requests of this process wait for one shared renewal. The renewal locks the row, looks again whether another process was faster, and only then uses the refresh token. It runs to its end even when all clients leave, because Keycloak may have replaced the token already.
4. If Keycloak refuses the refresh token, the session is over. If Keycloak does not answer, the old token serves until it expires; then the gate answers `503` and keeps the session.

## Proxy

The path and query are forwarded byte for byte, after a check that the path stays below `/api/`. Request headers go through a list of names that a backend might trust; the gate then sets its own. Bodies and responses are streamed, so the memory use does not depend on their size. The gate does not repeat a failed request and keeps no cookies between requests.

## Errors

Use cases raise subclasses of `ServiceError`. `ERROR_STATUS` in `app/api/errors.py` maps them to a status; `kind` becomes the problem type `urn:uye-gate:<kind>`. The [README](https://github.com/uye-ltd/uye-gate#answers-of-the-gate) lists them.

## Background tasks

Tasks created during a request inherit its context, including the structlog `request_id`. Start lifespan-scoped tasks with `context=contextvars.Context()` so request IDs do not leak into their logs:

```python
task = asyncio.create_task(worker(), context=contextvars.Context())
```

## Transactions

Every method of `SessionStore` is one transaction. Only the renewal keeps a transaction and its connection open during a request to Keycloak, limited by `APP_KEYCLOAK__TIMEOUT`. Database errors become `SessionsUnavailableError` and are logged without statements or parameters.
