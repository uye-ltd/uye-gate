# app package

The application package, split into layers. Details: [docs/architecture.md](../../../architecture.md) (layers, request flow, transactions). Each layer has its own page: run `uv run poe agent-docs src/app/<layer>`.

| Layer | Location | Contents |
| --- | --- | --- |
| api | `src/app/api/` | HTTP routers, wire schemas, error handlers, dependency wiring |
| infra | `src/app/infra/` | Storage clients, readiness checks, adapters for service ports |
| services | `src/app/services/` | Use cases, transport-independent types, errors, ports |
| core | `src/app/core/` | Logging, middleware, problem details, metrics, tracing |
| config | `src/app/config/` | Pydantic Settings and environment loading |

- `src/app/main.py` and `src/app/container.py` compose the layers; `main.py` is covered by the [api page](api/index.md).
- Dependencies follow HTTP → services ← infrastructure; infrastructure implements ports defined in services. `uv run poe lint-imports` enforces the rules.
- Services never import FastAPI, settings, or database drivers. Infrastructure never imports HTTP code.
- Expected failures raise a `ServiceError` subclass from services; `src/app/api/errors.py` renders them as RFC 9457 problem details.
- Keep mutable settings and storage state scoped to the application lifespan or request, never at module level.
