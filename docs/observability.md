# Observability

Each HTTP request receives a UUID `X-Request-ID`. A valid incoming UUID is preserved; other values are replaced. The ID is bound to structlog context and returned in the response. Responses also include `X-Content-Type-Options`, `X-Frame-Options`, and `Referrer-Policy` security headers; configure HSTS at the TLS reverse proxy. JSON access logs include method, route template (with router prefixes), status, duration, and client address. `/live`, `/ready`, and `/metrics` are measured but not access-logged. When tracing is active, every log record carries `trace_id` and `span_id`. Uvicorn's own access log is disabled, and unexpected exceptions are logged once as `unhandled_error` with the request ID. Set `APP_LOG_FORMAT=console` for readable local logs; it is the default in development. Paths are reported as route templates and query strings not at all, so no code, token or search term reaches a log. The loggers of the HTTP client stay at `WARNING` even with `APP_LOG_LEVEL=DEBUG`, because they would print URLs.

`/metrics` publishes these application metrics:

| Metric | Meaning |
| --- | --- |
| `app_http_requests_total` | Completed requests by method, route template, and status |
| `app_http_request_duration_seconds` | Request latency histogram by method and route template |
| `app_http_requests_in_progress` | HTTP requests currently being handled |
| `app_storage_available` | Latest availability probe for each configured backend: 1 up, 0 down |
| `app_database_operations_total` | Session operations in PostgreSQL by operation name and result |
| `app_database_operation_duration_seconds` | Duration histogram for them; a renewal is not included |
| `app_keycloak_requests_total` | Requests to Keycloak by site, operation (`exchange`, `refresh`, `logout`) and result |
| `app_upstream_failures_total` | Requests that a backend did not answer, by site and reason |
| `app_logins_total` | Finished logins by site and result: `ok` or the `login_error` |

The Prometheus client also exposes its default Python and process metrics. `/metrics` runs the same bounded, concurrent storage probes as `/ready` before exporting, reusing a result younger than `APP_READINESS_CACHE_TTL`. Avoid raw paths, IDs, query text, or user data in labels. `/metrics` shares the application port and must be restricted by the external reverse proxy. The default container uses one worker, avoiding Prometheus multiprocess setup.

Set `APP_OTLP_ENDPOINT` to a full OTLP/HTTP trace endpoint such as `http://collector:4318/v1/traces` to enable FastAPI request spans. Probes, `/metrics`, `/auth/*` and `/internal/*` are not traced. The gate passes its trace context to the backend. Without the setting tracing is inactive.

## Events worth an alert

| Event | Meaning |
| --- | --- |
| `keycloak_error` | Keycloak answered with an error; `error=unauthorized_client` means a wrong client secret, so nobody can sign in or renew |
| `keycloak_unreachable` | Keycloak did not answer |
| `session_undecryptable` | A stored session needs an encryption key that is not configured |
| `database_failed` | A session operation failed; signed-in users get `503` |
| `backend_request_failed` | A backend did not answer |
| `logout_token_refused` | Something other than the realm called the back channel, or the clocks differ |

Errors use RFC 9457 `application/problem+json` bodies with `type`, `title`, `status`, `detail`, `instance`, and `request_id`. Unexpected errors become a generic 500 problem and are logged server-side. Swagger UI and OpenAPI are disabled in production unless `APP_DOCS_ENABLED=true`.
