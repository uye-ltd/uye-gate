# Getting Started

## Run locally

Install uv (it provides the Python version in `.python-version`), then:

```bash
uv sync --all-extras --all-groups
uv run poe serve
curl http://127.0.0.1:8000/live
```

Without a site the gate serves only its probes. For a real login run the end-to-end test, which starts Keycloak with the realm files of `infra-keycloak`, a database, the gate and a small backend:

```bash
tests/e2e/run.sh ../infra-keycloak
```

A browser cannot use the gate without TLS and the public host name, because `__Host-` cookies are `Secure` and the redirect URI is exact.

## Quality checks

```bash
uv run poe check         # fmt-check, lint, lint-imports, typecheck, test
uv run poe quick         # lint, lint-imports, typecheck
uv run poe test-fast     # tests without coverage
uv run --all-extras --group docs properdocs build --strict
uv run pre-commit install
uv run poe agent-docs <path>   # agent docs (docs/agents/) that apply to a path
```

Tests run in parallel (pytest-xdist) and in random order (pytest-randomly prints the seed; reproduce a failure with `uv run poe test-fast -p randomly --randomly-seed=<seed>`). Sockets are blocked (pytest-socket). Integration tests need a migrated database and are collected only with `--live`: run `APP_POSTGRES_ORM__DSN=... uv run poe test-live`. Without the variable, `test-live` fails with a usage error; `poe test` does not collect them.

## Add behaviour

Put rules without transport in `src/app/services/`, calls to other systems in `src/app/infra/`, and thin routes in `src/app/api/`. Raise a service error for an expected failure; `src/app/api/errors.py` turns it into a problem response. A new login or proxy rule needs a test that fails without it.
