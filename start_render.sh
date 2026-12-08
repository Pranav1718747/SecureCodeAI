#!/bin/bash
set -euo pipefail

echo "==> Verifying PostgreSQL configuration and connectivity..."
python - <<'PY'
import os
import socket
import sys
import time
from urllib.parse import urlparse

sys.path.insert(0, os.path.join(os.getcwd(), "backend"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

db_url = os.environ.get("DATABASE_URL", "").strip()
parsed_host = None
parsed_port = 5432
if db_url:
    parsed = urlparse(db_url)
    parsed_host = parsed.hostname
    parsed_port = parsed.port or 5432
    print(f"Target DB: host={parsed_host}, port={parsed_port}, db={(parsed.path or '').lstrip('/')}, ssl={'sslmode=' in db_url.lower() or (parsed_host or '').endswith('.render.com')}")

import django
django.setup()
from django.db import connections
from django.db.utils import OperationalError

if parsed_host:
    try:
        socket.getaddrinfo(parsed_host, parsed_port)
    except socket.gaierror as exc:
        print(
            f"ERROR: Cannot resolve PostgreSQL hostname '{parsed_host}' ({exc}). "
            "This usually means DATABASE_URL in Render points to a deleted/expired Render database "
            "or uses an Internal Database URL from a different region/account. "
            "Update DATABASE_URL in the Render Dashboard with an active database's Connection String.",
            file=sys.stderr,
        )
        sys.exit(1)

max_attempts = 5
for attempt in range(1, max_attempts + 1):
    try:
        connections["default"].ensure_connection()
        print("PostgreSQL connection verified.")
        break
    except OperationalError as exc:
        print(f"DB connection attempt {attempt}/{max_attempts} failed: {exc}", file=sys.stderr)
        if attempt == max_attempts:
            print(
                "ERROR: Unable to connect to PostgreSQL. Verify DATABASE_URL, database status, and SSL settings.",
                file=sys.stderr,
            )
            sys.exit(1)
        time.sleep(3)
PY

echo "==> Running database migrations..."
python backend/manage.py migrate --noinput

echo "==> Seeding initial user credentials..."
python scripts/seed_db.py || true

echo "==> Starting memory-optimized Celery solo worker with auto-restart in background..."
(
  cd backend
  while true; do
    celery -A config worker -l INFO \
      --pool=solo \
      --concurrency=1 \
      --prefetch-multiplier=1 \
      --without-gossip \
      --without-mingle \
      --without-heartbeat || true
    echo "WARNING: Celery worker exited; restarting in 5s to keep scan queue serviced..." >&2
    sleep 5
  done
) &
CELERY_SUPERVISOR_PID=$!
trap 'kill "${CELERY_SUPERVISOR_PID}" 2>/dev/null || true' EXIT TERM INT

echo "==> Starting Daphne ASGI server on port ${PORT:-8000}..."
cd backend
exec daphne -b 0.0.0.0 -p "${PORT:-8000}" config.asgi:application
