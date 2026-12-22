#!/bin/sh
# Applies migrations as the schema owner, then starts the command without the owner's credentials.
set -eu

if [ -n "${APP_POSTGRES_ORM__MIGRATION_DSN:-}" ]; then
    alembic upgrade head
    unset APP_POSTGRES_ORM__MIGRATION_DSN
fi

exec "$@"
