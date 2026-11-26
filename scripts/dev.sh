#!/usr/bin/env bash
# Set up (first run) and start the Frameforge API for local development.
#   backend/scripts/dev.sh            # install/upgrade deps, migrate, run API with embedded render worker
#   SKIP_INSTALL=1 backend/scripts/dev.sh
set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python3}"
if [ ! -x .venv/bin/python ]; then
  echo "Creating virtual environment (.venv)…"
  "$PYTHON" -m venv .venv
fi
if [ -z "${SKIP_INSTALL:-}" ]; then
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -e '.[dev,postgres]'
fi
if [ ! -f .env ]; then
  echo "No backend/.env found; using defaults (SQLite at ./frameforge.db, media in ./media, exports in ./renders)."
  echo "Copy .env.example to .env to customise. Existing .env files are never overwritten by this script."
fi
.venv/bin/python -m alembic upgrade head
exec .venv/bin/python -m uvicorn app.main:app --reload --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}"
