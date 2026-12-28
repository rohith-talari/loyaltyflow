#!/usr/bin/env sh
set -eu

if [ "${RUN_MIGRATIONS:-false}" = "true" ]; then
  echo "[loyaltyflow-salon] Running Alembic migrations..."
  DATABASE_URL="${MIGRATION_DATABASE_URL:-$DATABASE_URL}" flask --app migrate.py db upgrade
fi

if [ "${RUN_SEED:-false}" = "true" ]; then
  echo "[loyaltyflow-salon] Running idempotent seed..."
  DATABASE_URL="${MIGRATION_DATABASE_URL:-$DATABASE_URL}" flask --app migrate.py seed
fi

exec "$@"
