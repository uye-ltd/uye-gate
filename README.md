# uye-gate

The login gateway of the UYE sites. It signs users in with Keycloak, keeps their tokens on the server and forwards `/api/*` to the backend of the site. The browser holds only an opaque session cookie.

- Every site has its own host name, Keycloak client and backend. Another site needs configuration only.
- **The backend decides about access.** The gate attaches the user's Keycloak access token when there is a session and forwards the request anonymously when there is none. It never evaluates roles.
- Rollout order and server setup live in `infra-keycloak`, `infra-ansible`, `infra-postgres` and `infra-edge`.

## Routes

| Route | Meaning |
| --- | --- |
| `GET /auth/login?next=/path` | Redirects to Keycloak. `next` must be a path of the site; anything else becomes `/` |
| `GET /auth/register?next=/path` | The same as `/auth/login`, but opens the registration page (`prompt=create`) |
| `GET /auth/callback` | Redeems the code, sets the session cookie, redirects to `next`, or to `/?login_error=<reason>` |
| `POST /auth/logout` | Ends the session here and in Keycloak, and with it those of the other sites. Always `204`; repeating it is harmless |
| `ANY /api/*` | Forwarded unchanged to the backend, streamed in both directions. No WebSockets |
| `POST /internal/backchannel-logout` | For Keycloak only, on the container network |
| `GET /live`, `/ready`, `/metrics` | Probes and Prometheus metrics, on any host name |

`login_error` is `denied` (the user cancelled), `expired` (stale or foreign callback), `failed` (refused by Keycloak, invalid, or below the level that the site asks for) or `unavailable` (Keycloak or the database is down). A page must show it and wait for the user: starting a new login by itself would loop.

`/auth/register` needs a realm with open registration; otherwise Keycloak shows an error page of its own. Somebody who is signed in sees the page too, and Keycloak then forgets its session in that browser: the next login on any site asks for the password. For a site with `__ACR_VALUES` a registration ends with `failed` when it stays below that level.

A login or a registration is an ordinary navigation to `/auth/login` or `/auth/register`, not a `fetch`. Logout is `fetch("/auth/logout", {method: "POST"})` followed by a reload.

### Answers of the gate

Errors of the gate are `application/problem+json`; `type` tells them apart from answers of the backend, which pass through unchanged, `401` and `403` included.

| Status | `type` | Cause |
| --- | --- | --- |
| 400 | `urn:uye-gate:invalid-request` | Dot segments, backslashes or control characters in the path |
| 403 | `urn:uye-gate:cross-origin` | A state-changing request that no page of the site sent |
| 413 | `urn:uye-gate:body-too-large` | Body above the limit of the site |
| 421 | `urn:uye-gate:unknown-site` | Host name without a site |
| 502 | `urn:uye-gate:backend-unavailable` | The backend cannot be reached or broke off before it answered |
| 503 | `urn:uye-gate:identity-unavailable` | Keycloak is needed and does not respond |
| 503 | `urn:uye-gate:sessions-unavailable` | The database does not respond |
| 504 | `urn:uye-gate:backend-timeout` | The backend was silent for too long |

A `503` carries `Retry-After: 5`. It does not mean that the user is signed out.

### When something is down

| Situation | Signed-in user | Anonymous user |
| --- | --- | --- |
| Keycloak down, access token still valid | Works until the token expires, at most 5 minutes | Works; login shows `unavailable` or Keycloak's own error |
| Keycloak down, access token expired | `503`; the session is kept and works again afterwards | Works |
| Keycloak refuses the renewal (logout, disabled user, expired session) | The session is deleted, the request continues anonymously, the cookie is cleared | — |
| Keycloak rejects the gate's own client credentials | As Keycloak down, and `error` in the log | Works; login shows `unavailable` |
| Database down | `503` | Works; login shows `unavailable` |
| Backend down | `502` | `502` |

## Sessions and security

- Authorization code flow with PKCE S256, `state` and `nonce`. The gate checks signature (RS256 only), issuer, audience, authorized party, lifetimes, nonce and `iss` of the callback.
- A site can ask for an authentication level (`__ACR_VALUES`). The gate requests it and opens a session only when the claim `acr` of the ID token is one of the values. Renewed tokens keep the level.
- Cookies `__Host-uye-session` and, during a login, `__Host-uye-login`: `Secure`, `HttpOnly`, `SameSite=Lax`, no `Domain`. The login cookie is encrypted and lives for 30 minutes.
- The database holds a SHA-256 hash of the session ID and the encrypted tokens. A copy of it lets nobody in.
- A session ends after 30 days, or earlier when the Keycloak session does. Expired rows are deleted every hour.
- An access token is renewed 30 seconds before it expires. Parallel requests share one renewal, and a row lock serializes two processes, so refresh token rotation is safe.
- A role change or a disabled account takes effect with the next renewal, within 5 minutes. A logout in Keycloak ends the session at once through the back channel.
- State-changing requests need the site's own `Origin` or `Sec-Fetch-Site: same-origin`. Clients that send neither get `403`.
- The backend never receives the gate's cookies or client-supplied `Authorization`, identity and forwarding headers. Other cookies pass. The gate sets `Host`, `X-Forwarded-Host`, `X-Forwarded-Proto`, `X-Forwarded-For`, `X-Request-ID` and trace headers.
- Logs contain route templates, never query strings, cookies, codes or tokens. `/auth/*` and `/internal/*` are not traced.

## Runtime contract

### Deployment

| Item | Value |
| --- | --- |
| Image | `ghcr.io/uye-ltd/uye-gate`, linux/amd64, one process, user 10001, read-only root with a `/tmp` tmpfs |
| Port | 8000 in the container, `127.0.0.1:8017` on the host |
| Health | `/live` for the container, `/ready` for traffic (`503` while the database is down) |
| Networks | Keycloak's network, where the gate needs the alias `uye-gate`; the database network; a network with the backends |
| Database | A tenant `uye_gate`: a role without DDL for the service, the schema owner for migrations. About 10 connections. Transaction pooling is fine for the service, not for migrations |
| Migrations | Run at container start when `APP_POSTGRES_ORM__MIGRATION_DSN` is set; the service process does not keep that variable |

### Environment

| Variable | Value |
| --- | --- |
| `APP_ENVIRONMENT` | `production` |
| `APP_ENCRYPTION_KEY` | Secret, see [Credentials](#credentials) |
| `APP_ENCRYPTION_KEY_PREVIOUS` | Secret, only during a key rotation |
| `APP_KEYCLOAK__ISSUER` | `https://auth.uye.rocks/realms/uye` |
| `APP_KEYCLOAK__INTERNAL_URL` | `http://keycloak:8080/realms/uye` |
| `APP_POSTGRES_ORM__DSN` | Secret. Service role |
| `APP_POSTGRES_ORM__MIGRATION_DSN` | Secret. Schema owner, direct connection |
| `APP_POSTGRES_ORM__MAX_OVERFLOW` | `5`, for 10 connections with the default pool |
| `APP_SITES__LEXIKON__HOST` | `lexikon.uye.rocks` |
| `APP_SITES__LEXIKON__UPSTREAM` | `http://lexikon-api:8000` |
| `APP_SITES__LEXIKON__CLIENT_ID` | `lexikon` |
| `APP_SITES__LEXIKON__CLIENT_SECRET` | Secret. Equals `LEXIKON_CLIENT_SECRET` of `infra-keycloak` |
| `APP_SITES__UYEPRESS__HOST` | `press.uye.rocks` |
| `APP_SITES__UYEPRESS__UPSTREAM` | `http://uyepress-server:8010` |
| `APP_SITES__UYEPRESS__CLIENT_ID` | `uyepress` |
| `APP_SITES__UYEPRESS__CLIENT_SECRET` | Secret. Equals `UYEPRESS_CLIENT_SECRET` of `infra-keycloak` |
| `APP_SITES__UYEPRESS__ACR_VALUES` | `2` |
| `APP_SITES__UYEPRESS__MAX_BODY_BYTES` | `31457280` |
| `FORWARDED_ALLOW_IPS` | `*`, because only the edge reaches the loopback port |
| `APP_OTLP_ENDPOINT` | Optional trace endpoint |

[.env.example](.env.example) lists every setting with its default. A site without variables does not exist, and the gate starts without it. **An incomplete site stops the start, and with it all sites**, so set the variables of a site together. Adding a site ends no session.

### Edge

- Send `/auth/` and `/api/` of the site to the gate, with the original `Host`. Never route `/internal/`, `/metrics`, `/live` or `/ready`.
- Overwrite `X-Forwarded-For`, `X-Forwarded-Proto` and `X-Forwarded-Host`.
- Do not log the query string of `/auth/`: the callback carries a one-time code.
- Allow bodies up to the limit of the site and do not retry requests. For streaming, switch response buffering off.
- API tokens of the site itself, such as `Bearer lx_…`, must go to the backend directly: the gate removes every incoming `Authorization`.

### Backend

- Verify the access token on every request: RS256, keys from `http://keycloak:8080/realms/uye/protocol/openid-connect/certs`, `iss` equal to the issuer, `aud` containing the audience of the site (`lexikon-api`, `uyepress-api`), and `exp`.
- Identify users by `sub`. Never use `email` as a key; trust it only when `email_verified` is `true`.
- Read access from the claim `roles`. It is absent when the user has none. Answer `401` without a token and `403` without the role.
- If the site asks for a level, compare the claim `acr` as well, as a string, and answer `403` with a `type` of its own below it. The gate checks the login, the backend every token.
- Refuse a token with a wrong audience, also from the container network. Ignore identity headers.
- Be reachable only through the gate and, if the site has API tokens, the edge.

### uyepress

The realm side is in the README of `infra-keycloak`, "uyepress" and "Levels".

| Item | Value |
| --- | --- |
| Backend | `uyepress-server`, port 8010, on the network shared with the gate and on Keycloak's network for the keys. Audience `uyepress-api`, role `admin`, `acr` equal to `"2"` |
| Edge | `/auth/` and `/api/` to `127.0.0.1:8017` with `client_max_body_size 30m`. `/api/v1/public/` and everything else stay where they are: the gate never sees public requests |
| Body limit | 30 MiB, as at the edge. A cover may have 25 MiB, so one that is slightly too large gets the message of the backend |
| Long requests | None; lookups run in the background. The default of 60 seconds of silence is enough |
| WebSocket, server-sent events, API tokens | None. The edge needs no exception for `Authorization` |

### Add a site

1. Add a client with its audience and roles to `infra-keycloak`. The redirect URI is `https://<host>/auth/callback`, the back-channel logout URL `http://uye-gate:8000/internal/backchannel-logout`.
2. Add `APP_SITES__<NAME>__HOST`, `__UPSTREAM`, `__CLIENT_ID` and `__CLIENT_SECRET`, and connect the gate to the network of the backend.
3. If needed, set `__MAX_BODY_BYTES` (a 25 MiB upload needs about `27262976` because of the multipart envelope), `__RESPONSE_TIMEOUT` and `__ACR_VALUES`. For the latter Keycloak needs a login flow with levels, and the client a `minimum.acr.value`.
4. Route `/auth/` and `/api/` of the host at the edge.

## Credentials

Secrets are `SecretStr` values, masked in logs and reprs. Keep them in the deployment secret store or the untracked `.env`, never in the repository.

| Variable | How to obtain it |
| --- | --- |
| `APP_ENCRYPTION_KEY` | `openssl rand -hex 32` |
| `APP_SITES__<NAME>__CLIENT_SECRET` | `openssl rand -hex 32`; give the same value to the client in Keycloak |
| `APP_POSTGRES_ORM__DSN` | `postgresql+psycopg://USER:PASSWORD@HOST:PORT/uye_gate` with the service role of the tenant |
| `APP_POSTGRES_ORM__MIGRATION_DSN` | The same with the owner role and the direct address of PostgreSQL |

**Rotate the encryption key:** move the value to `APP_ENCRYPTION_KEY_PREVIOUS`, set a new `APP_ENCRYPTION_KEY` and restart. Stored tokens are encrypted anew at their next renewal. Remove the previous key after 30 days. After a leak, set a new key without the previous one: every user has to sign in again.

**Rotate a client secret:** change it in Keycloak and here together. In between, renewals fail as if Keycloak were down and sessions survive.

## Development

```bash
uv sync --all-extras --all-groups
uv run poe check        # format check, lint, import contracts, type check, tests
uv run poe quick        # lint, import contracts, type check
uv run poe test-live    # tests/integration against PostgreSQL (needs APP_POSTGRES_ORM__DSN)
uv run poe fmt          # rewrite formatting
uv run pre-commit install

tests/e2e/run.sh ../infra-keycloak    # a real Keycloak with the realm files; about 3 minutes
```

The end-to-end test uses its own Compose project, random secrets and the ports 18116–18118 and 18125 (`TEST_KEYCLOAK_PORT`, `TEST_GATE_PORT`, `TEST_GATE_SECOND_PORT`, `TEST_MAILPIT_PORT`). See [getting started](docs/getting_started.md) and [architecture](docs/architecture.md). [AGENTS.md](AGENTS.md) holds the rules for coding agents.

## Stack

- **[FastAPI](https://fastapi.tiangolo.com/)** + **[Uvicorn](https://www.uvicorn.org/)** — async web framework and server
- **[Pydantic Settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/)** — environment-based configuration
- **[structlog](https://www.structlog.org/)** — structured JSON logs; console output in development
- **[SQLAlchemy](https://www.sqlalchemy.org/)** + **[Alembic](https://alembic.sqlalchemy.org/)** — PostgreSQL sessions and migrations
- **[Prometheus client](https://prometheus.github.io/client_python/)** + **[OpenTelemetry](https://opentelemetry.io/)** — metrics and optional traces
- **[uv](https://docs.astral.sh/uv/)** — package management and build backend
- **[Ruff](https://docs.astral.sh/ruff/)** — linting and formatting
- **[MyPy](https://mypy.readthedocs.io/)** — strict type checking
- **[pytest](https://docs.pytest.org/)** + **[pytest-xdist](https://github.com/pytest-dev/pytest-xdist)** + **[pytest-randomly](https://github.com/pytest-dev/pytest-randomly)** — parallel tests in random order with coverage enforcement
- **[import-linter](https://import-linter.readthedocs.io/)** — layer boundary contracts
- **[poethepoet](https://poethepoet.natn.io/)** — task runner
- **[commitizen](https://commitizen-tools.github.io/commitizen/)** — Conventional Commits + automated versioning and CHANGELOG
- **[ProperDocs](https://properdocs.org/)** + **[Material for MkDocs](https://squidfunk.github.io/mkdocs-material/)** — documentation site

## CI/CD

`.github/workflows/ci.yml` checks pull requests: formatting, lint, import contracts, strict MyPy, tests with 95% branch coverage, the lowest allowed dependencies, migrations and sessions on PostgreSQL, the end-to-end login, package, docs, dependency audit, and the container with a vulnerability scan.

`.github/workflows/deploy.yml` releases every push to `main`. It repeats the checks, pushes the image with the commit SHA as its tag, signs the digest with cosign (keyless) and then moves `latest` to it. The image is a single manifest with the label `org.opencontainers.image.revision`. CI never connects to the server; the executor there verifies all of this and installs the image. See [deployment](docs/deployment.md).

## Author

Igor Lashkov — rwrotson@yandex.ru
