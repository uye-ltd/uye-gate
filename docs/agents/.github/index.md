# .github

CI/CD workflows, Dependabot, and pre-commit hooks.

- `.github/workflows/ci.yml` triggers on pull requests to `main` and `dev` and on pushes to `dev`, and is reusable via `workflow_call`. Workflow permissions are `contents: read`; actions are pinned to commit SHAs. Parallel jobs:
    - **`quality`** — `poe fmt-check`, `poe lint`, `poe lint-imports`, `poe typecheck`.
    - **`test`** — `poe test` (95% branch coverage) on Ubuntu.
    - **`lowest`** — installs the lowest allowed direct dependencies with every storage extra (`--resolution lowest-direct`) and runs pytest; it checks the declared lower bounds, which the lock does not.
    - **`integration`** — starts PostgreSQL, applies migrations, runs `alembic check`, then `poe test-live`.
    - **`build`** — `uv build`, `properdocs build --strict`, `poe audit`.
    - **`e2e`** — `tests/e2e/run.sh` with a pinned commit of `infra-keycloak`; raise the pin when the realm files change in a way that matters here.
    - **`container`** — builds the `production` image, scans it with Trivy (CRITICAL/HIGH vulnerabilities with an available fix fail the job), then polls `/live` of the running image for up to 30 seconds.
- `.github/workflows/deploy.yml` runs on every push to `main`: the CI jobs, then **`publish`** (build, push with the commit SHA as tag, cosign keyless signature) and **`promote`** (verify the signature, move `latest` to the same digest). The executor on the server checks the workflow name, the ref, both tags, the revision label and a single manifest, so none of these may change here alone.
- Dependabot opens weekly PRs for uv dependencies (`uv.lock`), Docker, Docker Compose, GitHub Actions, and pre-commit hooks (`.github/dependabot.yml`).
- `uv run pre-commit install` installs the pre-commit, commit-msg, and pre-push hooks; `uv run pre-commit run --all-files` runs them on all files.
