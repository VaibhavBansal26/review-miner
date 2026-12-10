#!/usr/bin/env bash
# Start Postgres (pgvector) and the app on http://localhost:8780
set -e
cd "$(dirname "$0")"
docker compose up -d --wait
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "${PORT:-8780}"
