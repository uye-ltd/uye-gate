# migrations

The Alembic environment of the session table.

- `alembic.ini` points to `migrations/`, and mypy checks it. The container runs `alembic upgrade head` at start as the schema owner (`APP_POSTGRES_ORM__MIGRATION_DSN`); the service role has no DDL rights.
- ORM models inherit from `app.infra.storage.models.Base` and are imported in `migrations/env.py`.
- Add an Alembic revision for every ORM schema change: `uv run alembic revision --autogenerate -m '<message>'`, then review it.
- Verify a revision against a migrated PostgreSQL database: `uv run poe migrate`, `uv run alembic check`, then `uv run poe test-live` with `APP_POSTGRES_ORM__DSN` set. CI runs the same sequence in the `integration` job.
- During a deploy the previous image runs on the new schema, and a rollback must too: a breaking change needs two releases.
