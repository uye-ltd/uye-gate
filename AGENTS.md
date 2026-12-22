# AGENTS.md

Repository conventions for coding agents. This file holds the rules that apply everywhere; area rules live in `docs/agents/`.

## Project Overview

The login gateway of the UYE sites: Keycloak login, server-side sessions, and a proxy for `/api/*`. Layers: HTTP → services ← infrastructure; see [docs/architecture.md](docs/architecture.md). README holds the runtime contract with `infra-ansible`, `infra-edge`, `infra-keycloak` and the backends; update it and the consumers together.

Distribution: `uye-gate` | Package: `app` (`src/app/`) | Environment prefix: `APP_` | Tooling: uv, Python 3.14+

## Agent docs

`docs/agents/` mirrors the repository tree: `docs/agents/<dir>/index.md` holds the rules for `<dir>` and everything below it. Before editing a file, read every existing `index.md` on its path, outermost first; inner rules refine outer ones. `uv run poe agent-docs <path>` lists them. A missing page means no rules beyond the parent's. Files in the repository root are covered here: see Dependencies and Deployment below; `properdocs.yml` follows the [docs page](docs/agents/docs/index.md). An optional `## Decisions` section records intentional choices; do not "fix" them.

## Commands

```bash
uv sync --all-extras --all-groups
uv run poe serve
uv run poe check            # fmt-check, lint, lint-imports, typecheck, test (95% branch coverage)
uv run poe quick            # lint, lint-imports, typecheck (no formatting check or tests)
uv run poe test-fast        # pytest without coverage, parallel, random order (not the full suite)
uv run poe test-live        # tests/integration (--live) against PostgreSQL; needs APP_POSTGRES_ORM__DSN
uv run poe fmt              # ruff format . (rewrites files)
uv run poe migrate          # alembic upgrade head
uv run poe audit            # pip-audit over locked dependencies
tests/e2e/run.sh ../infra-keycloak  # production image against a real Keycloak; needs Docker, about 3 minutes
uv run poe agent-docs <path>  # list the agent docs that apply to a path
uv run --all-extras --group docs properdocs build --strict
```

Others: `fmt-check`, `lint`, `lint-imports`, `typecheck`, `test`, `docs` (see `[tool.poe.tasks]` in `pyproject.toml`). Repository tooling scripts live in `scripts/`.

If the default uv cache is not writable (for example, in an agent sandbox) and dependencies are synced, run `UV_CACHE_DIR=<writable tmp dir> uv run --offline poe check`. A failed loopback request from a sandbox does not prove that a local server is down.

## Change Workflow

- Inspect `git status` before editing. Preserve existing uncommitted changes and limit edits to the requested task.
- When working from an active staged plan in `docs/plans/`, read it before work, implement only the first incomplete stage, append dated evidence, and stop at the stage boundary. Delete a plan once all its stages are done.
- Run `uv run poe check` after code changes. After documentation, `properdocs.yml`, or public docstring changes, also run `uv run --all-extras --group docs properdocs build --strict`.
- Do not lower coverage thresholds, disable checks, relax import-linter contracts, or add lint and type suppressions solely to pass CI. Explain necessary suppressions at the affected line.
- Use non-rewriting checks (`poe fmt-check`, `poe lint`) for verification; run formatters or `--fix` only when intentionally editing files. Pre-commit's Ruff hooks rewrite files.
- The Claude Code hooks in `.claude/` run `ruff format` and `ruff check --fix` on the Python file just edited (an intentional edit) and, at Stop, run `poe quick` when Python files changed during the turn; they do not replace `poe check`.
- Report which checks ran, which were skipped, and why. Without `APP_POSTGRES_ORM__DSN`, report integration tests as not run (they are collected only by `poe test-live`), not as verified. CI also runs the lowest-dependency job, a migrated PostgreSQL integration job, package, docs, and container builds, and security scans.
- The default application must start and pass `/live` and `/ready` without credentials or an external service. A backend outage affects `/ready`, not `/live` or process startup.
- Tests never use the network, except `tests/integration/` under `--live`, and pass in random order without depending on process-wide state.
- Every secret setting is a `SecretStr` and gets step-by-step instructions in a README "Credentials" section in the same change; secrets stay out of logs and reprs.
- When changing settings, endpoints, or deployment, update `.env.example`, README, and the docs.
- Do not edit generated docs pages (configuration, API reference); edit `Settings` field descriptions and source docstrings instead.
- Keep `.env` and secrets untracked.

## Rules of the Gate

- The repository is public. No personal data and no secrets, not even examples that look real.
- The backend decides about access. Never evaluate roles here and never answer `401` or `403` for the backend.
- Tokens, codes, cookies, client secrets and query strings of `/auth/*` never reach logs, traces, metrics, errors or the browser.
- Keycloak or database outages never delete a session; only a refused refresh token, a logout or the expiry does.
- A new site must need configuration only.
- A merge to `main` is a production release.

## Commit Handoff

- Use Conventional Commits in English without attribution to tools. Never push to `main`; open a pull request.

## Dependencies

- Put runtime imports in `[project].dependencies`, the database drivers in the `postgres-orm` extra, development tools in the `dev` group, and documentation tools in the `docs` group.
- Change dependencies through uv (`uv add`, `uv remove`) so `pyproject.toml` and `uv.lock` change together. Verify the lock with `uv sync --locked --all-extras --all-groups`.
- Raise a direct dependency's lower bound when code needs a newer API. Verify new or upgraded dependencies against their declared lower bounds and the CI `lowest` job; the locked environment alone does not check them.
- Do not import packages that are installed only as transitive dependencies. The "Transitive dependencies are not imported directly" contract enforces this; add a package's import name there when a new transitive dependency appears in `uv.lock`.
- Security floors for transitive dependencies go in `[tool.uv] constraint-dependencies`; raise them only as `poe audit` requires. `poe audit` exports all locked groups and extras to `requirements-audit.txt` (untracked).
- Use the project environment for tools. Do not install packages manually into `.venv` or treat local installations as declared dependencies.
- `[tool.mypy] files` lists only existing directories (mypy fails on a missing path).
- The uv build backend loads `app` from `src/` (`[tool.uv.build-backend]`, `module-name = "app"`, `module-root = "src"`). `src/app/py.typed` marks the package as typed (PEP 561). See the [build backend notes](docs/notes.md#build-backend).
- Versioning: `uv run cz bump` bumps the version, updates `CHANGELOG.md`, and tags; `uv run cz changelog` updates the changelog only. See [Commitizen & Versioning](docs/notes.md#commitizen--versioning).

## Python Style

- Use absolute `app.` imports; Ruff bans relative imports.
- Import a module or package whose name starts with `_` only from modules in the same package and its subpackages.
- Frozen models used as default argument values are registered in `[tool.ruff.lint.flake8-bugbear] extend-immutable-calls` in `pyproject.toml`.

### Typing

- MyPy runs with `strict = true`, `explicit-override`, and the Pydantic plugin over `src/`, `tests/`, `migrations/`, `docs/`, and `scripts/`. All new code must have complete type annotations. Prefer `X | Y` over `Optional[X]`.
- Annotate every module-level and class-level `UPPER_CASE` constant as `Final[T]` with an explicit type, never bare `Final`. Give constant collections a read-only type (`Mapping`, `tuple`, `frozenset`), because `Final` only prevents rebinding.
- Mark concrete classes that are not extension points with `@final`: dataclasses, adapters, leaf errors, middleware. Leave base errors, `Protocol` ports, Pydantic models, and ORM models open.
- Decorate every method that overrides a base class method with `@override`; MyPy enforces this.
- Define service ports as `Protocol` classes. Return `Self` from `__aenter__` and fluent methods.
- Use PEP 695 syntax: `class Spec[T]`, `def get[T]`, and `type Alias = ...`. Do not declare `TypeVar` or `TypeAlias`.
- Use `Literal` for closed sets of values and `assert_never` in the final branch of a `match` or `if` chain over them.
- Declare FastAPI dependencies as `Annotated[T, Depends(...)]` and reuse module-level aliases.
- Import optional drivers under `TYPE_CHECKING`. Use `cast("T", value)` only where narrowing is impossible.
- Use `TypeIs` for custom narrowing functions and `Never` as the return type of functions that always raise.
- Prefer `object` over `Any`; use `Any` only at untyped library boundaries.
- Import abstract collection types (`Callable`, `Iterator`, `Mapping`, `Sequence`) from `collections.abc`, not `typing`.

### Formatting

- Keep function signatures, calls, and collection literals on one line when they fit. When they need wrapping, put one parameter, argument, or item on each line. Add a trailing comma after the last entry when there are two or more entries so Ruff preserves the layout.
- Omit optional trailing commas in single-entry forms. Keep the required comma in a single-element tuple and any comma Ruff inserts in a wrapped signature with one parameter.

## Documentation and Comments

- Write code, docs, comments, and commit messages in English. Keep documentation, docstrings, and comments short and factual. Describe each entity's purpose without editorial commentary or tutorials.
- Do not add module docstrings. Package docstrings in `__init__.py` are optional. Put package behavior and important module details in `docs/` or the matching `docs/agents/<dir>/index.md`.
- Give public classes, functions, and ordinary methods a docstring. Prefer one line describing their overall purpose; do not repeat names, signatures, or type annotations. Ruff checks these in application code. Test functions, fixtures, and standard `dunder` methods are exempt.
- Add docstrings to protected or private objects only when they explain behavior that is not clear from code.
- Keep inline comments only for non-obvious behavior or decisions. Put a short comment on the relevant line when it fits; otherwise place it immediately above. Retain necessary tool directives such as `# noqa` and `# type: ignore`.
- A comment placed above a line or group of lines applies only to it. Separate that line or group from the code before and after it with a blank line, unless it starts or ends a block, so the comment's scope is clear. At module and class level, give each commented constant or attribute its own block, and keep uncommented related definitions together in one block.
- In long functions, methods, and tests, separate logical steps (input validation, setup, execution, result handling; arrange, act, assert) with a single blank line. Do not add comments to label the steps. Keep short functions compact.
- At module level, keep `UPPER_CASE` constants and lowercase objects (loggers, imported modules, routers, apps) in separate blocks divided by a blank line.
- Prefer clearer names and more precise types over comments that restate code.

## Deployment

User documentation: [docs/deployment.md](docs/deployment.md).

- The `Dockerfile` has `base`, `builder`, `development`, and `production` stages. The Python base image is pinned by digest and the uv image by version; Dependabot updates both. The production image includes the `postgres-orm` extra.
- The production image runs one Uvicorn worker as a non-root user, logs to stdout, uses `/live` as its healthcheck, applies pending Debian security updates at build time, and removes `pip`. It trusts proxy headers (`--proxy-headers`) from `FORWARDED_ALLOW_IPS`.
- `compose.yml` binds the app to `127.0.0.1:${APP_PORT:-8000}`, runs with a read-only root filesystem and a `/tmp` tmpfs, rotates container logs, and has a `migrate` profile service. `FORWARDED_ALLOW_IPS=*` is safe only while the port stays bound to localhost; set proxy addresses otherwise.
- `compose.dev.yml` adds the hot-reload `development` stage and an optional `postgres` profile.
- `infra-edge` terminates TLS and routes only `/auth/` and `/api/`; `/internal/`, `/metrics` and the probes stay internal.
- `infra-ansible` owns the production manifest and secrets. `compose.yml` is for local use.
- Lint Dockerfiles with hadolint (pre-commit hook). Verify image changes with `docker build --target production .`.

## Decisions

- Service ports are `Protocol` classes, not ABCs, so adapters and fakes satisfy them structurally.
- Ruff `COM812` stays disabled: it conflicts with the formatter and with omitting trailing commas in single-entry forms.
- The image runs one Uvicorn worker: Prometheus metrics are per process and not configured for multiprocess mode.
