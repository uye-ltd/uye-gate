# app package

The application package, split into layers. Details: [docs/architecture.md](../../../architecture.md) (layers, request flow, transactions). Each layer has its own page: run `uv run poe agent-docs src/app/<layer>`.

| Layer | Location | Contents |
| --- | --- | --- |
| api | `src/app/api/` | Login, proxy and back-channel routes, cookies, error handlers, dependency wiring |
| infra | `src/app/infra/` | Keycloak client, backend transport, encryption, session storage |
| services | `src/app/services/` | Login attempt, session lifecycle, browser rules, sites, errors, ports |
| core | `src/app/core/` | Logging, middleware, problem details, metrics, tracing |
| config | `src/app/config/` | Pydantic Settings and environment loading |

- `src/app/main.py`, `src/app/bootstrap.py` and `src/app/container.py` compose the layers; `src/app/worker.py` deletes expired sessions. `main.py` is covered by the [api page](api/index.md).
- Dependencies follow HTTP → services ← infrastructure; infrastructure implements ports defined in services. `uv run poe lint-imports` enforces the rules.
- Services never import FastAPI, settings, or database drivers. Infrastructure never imports HTTP code.
- Expected failures raise a `ServiceError` subclass from services; `src/app/api/errors.py` renders them as RFC 9457 problem details.
- Keep mutable settings and storage state scoped to the application lifespan or request, never at module level.
- Never log, trace or raise with a token, code, cookie, client secret, `state`, `nonce` or query string. `tests/core/test_privacy.py` checks it; extend it with every new place that touches one.
