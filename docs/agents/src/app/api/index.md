# api layer

HTTP routers, wire schemas, error handlers, and dependency wiring.

- `src/app/main.py` defines the `create_app()` factory (run with `uvicorn app.main:create_app --factory`) and owns lifespan startup and shutdown. Lifespan yields the `AppContainer` as request state; HTTP providers read it from the current `Request`.
- `src/app/api/health.py` provides `/live` and dependency-aware `/ready`. `/live` never touches storage.
- `auth.py` serves the browser, `backchannel.py` serves Keycloak, `proxy.py` forwards `/api/`. Their order in `main.py` does not matter: the prefixes are disjoint.
- `dependencies/site.py` selects the site by the exact `Host`. Every new public route must use it.
- Raise service errors instead of catching them; `src/app/api/errors.py` renders them as RFC 9457 problem details through the `ERROR_STATUS` table (one line per error kind). Only `/auth/callback` turns them into a redirect.
- `src/app/api/dependencies/` provides the container, storage and the current site.
- State-changing routes call `require_same_origin`.
- Routers import services and wire schemas, never infrastructure modules directly (the dependency layer does).
- Test status codes, problem details, cookies and forwarded headers. See the [test guide](../../../tests/index.md).

## Decisions

- The proxy removes headers by a deny-list, because backends need ordinary headers that the gate cannot foresee. A backend must never trust an identity header; the access token is the only identity.
- `/auth/logout` accepts only `POST`: a link or an image must not sign a user out.
- Callback errors return to `/?login_error=…` instead of an error page of the gate, and nothing starts a login automatically.
- Keycloak being down never deletes a session.
