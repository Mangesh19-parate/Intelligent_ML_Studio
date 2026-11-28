#!/usr/bin/env bash
set -e

echo "=== Starting Intelligent ML Studio ==="
echo "Port: ${PORT:-8000}"
echo "Environment: ${ENV:-production}"

# Run database migrations to ensure PostgreSQL schema is completely up-to-date
echo "Running database migrations via Alembic..."
cd apps/backend && alembic -c alembic.ini upgrade head && cd ../..

# Start uvicorn server with production settings
echo "Starting Uvicorn..."
exec uvicorn app.main:app --app-dir apps/backend --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips='*'
