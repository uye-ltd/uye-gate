# tests

Unit, integration, and end-to-end tests.

- `tests/` mirrors the layers: `services/`, `api/`, `infra/`, `core/`, `config/`, plus `integration/` and `e2e/`.
- Tests run in parallel (pytest-xdist) and in random order (pytest-randomly); warnings are errors and each test has a 30-second timeout. `poe test` enforces 95% branch coverage. Reproduce an order-dependent failure serially with `uv run pytest -n 0 -p randomly --randomly-seed=<seed>`, using the seed pytest prints; under xdist the seed alone does not reproduce the order.
- `tests/realm.py` is a Keycloak realm with real signatures, `tests/backend.py` a site backend, `tests/fakes.py` holds the session store and clock, and `tests/conftest.py` the fixtures. Autouse fixtures remove `APP_*` variables, run each test in a temporary working directory (so a local `.env` is not read), and restore logging and structlog configuration.
- `tests/test_package.py` imports `app` and `app.main` in fresh interpreters and checks that import reads no `.env`, configures no logging, and loads no optional storage drivers; a further test imports every module found by `pkgutil.walk_packages` and runs the same checks except the driver one. A test requires a `description` on every setting.
- Use the `fake_backends` fixture to stub storage clients.
- `tests/e2e/run.sh <infra-keycloak checkout>` drives the production image against a real Keycloak and searches logs and database for secrets. Run it after a change to login, renewal, logout, proxying or the image. Its helpers `checks` and `keycloak_client` come from the tests of `infra-keycloak`.
- Tests never use the network: pytest-socket disables sockets (Unix sockets stay allowed for xdist). Only `tests/integration/` may use it, with `pytestmark = pytest.mark.enable_socket`.
- `tests/integration/` is collected only with `--live` (`tests/conftest.py`), so `poe test` and `poe check` skip it. With `--live` and no `APP_POSTGRES_ORM__DSN`, `tests/integration/conftest.py` raises `pytest.UsageError`. Run it with `uv run poe test-live` against a migrated database (serial, fixed order, reads an optional `.env`).
- When tests need an external program, check for it once in `pytest_configure` and raise `pytest.UsageError` with one clear message.
- For endpoint changes, test status codes, problem details, and what happens while Keycloak, the database or the backend is down.
- Test use-case behavior without FastAPI or a database; test the HTTP mapping separately.
- Test functions and fixtures need type annotations (mypy strict covers `tests/`) but no docstrings.
- Wait on events, conditions, or fake clocks instead of fixed `sleep` calls.
- Run a focused file or `-k` selection before the full suite.
