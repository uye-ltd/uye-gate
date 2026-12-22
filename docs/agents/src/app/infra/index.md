# infra layer

Keycloak client, backend transport, encryption, and session storage.

- `src/app/infra/storage/` contains optional async clients, readiness checks, and adapters for service ports. It never imports FastAPI, Starlette, or `app.api`.
- Each backend is a `BackendSpec` entry in `BACKENDS` (`base.py`). Its module provides `async def create_handle(settings) -> StorageHandle`, and the spec name matches the `Settings` field and the readiness metric label. `StorageManager` creates configured clients, registers cleanup as each one is created, probes readiness concurrently, and closes everything at shutdown.
- HTTP code gets clients through `require(SPEC)` or `acquire(storage, SPEC)` in `app/api/dependencies/storage.py`.
- `keycloak.py` implements `IdentityProvider`. Only `invalid_grant` ends a session; every other error of the token endpoint counts as an outage, so a wrong client secret signs nobody out. Its client follows no redirects, keeps no cookies and ignores proxy variables.
- `storage/sessions.py` implements `SessionStore`. It stores a hash of the session ID and encrypted tokens. A renewal locks its row; see the [migrations guide](../../../migrations/index.md) for schema changes.
- `upstream.py` uses the HTTP transport directly: no redirects, cookies, retries or decompression between browser and backend.
- `crypto.py` derives one key per purpose. The first key encrypts, all configured keys decrypt.
- Client creation must not require a reachable server at startup; an outage affects `/ready` only.
