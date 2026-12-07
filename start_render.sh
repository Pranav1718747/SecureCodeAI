#!/bin/bash
set -euo pipefail

echo "==> Verifying PostgreSQL connectivity..."
python - <<'PY'
import os
import sys
import time
from urllib.parse import urlparse

sys.path.insert(0, os.path.join(os.getcwd(), "backend"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

db_url = os.environ.get("DATABASE_URL", "").strip()
if db_url:
    parsed = urlparse(db_url)
    print(f"Target DB: host={parsed.hostname}, port={parsed.port or 5432}, db={(parsed.path or '').lstrip('/')}, ssl={'sslmode=' in db_url.lower() or (parsed.hostname or '').endswith('.render.com')}")

import django
django.setup()
from django.db import connections
from django.db.utils import OperationalError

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
                "ERROR: Unable to connect to PostgreSQL. Check that Render database 'securecode-db' is active "
                "(free-tier Render Postgres databases expire after 30 days), DATABASE_URL is set, and external URLs use SSL.",
                file=sys.stderr,
            )
            sys.exit(1)
        time.sleep(3)
PY

echo "==> Running database migrations..."
python backend/manage.py migrate --noinput

echo "==> Seeding initial user credentials..."
python scripts/seed_db.py || true

echo "==> Starting memory-optimized Celery worker in background..."
(
  cd backend
  celery -A config worker -l INFO \
    --concurrency=1 \
    --prefetch-multiplier=1 \
    --max-tasks-per-child=20 \
    --without-gossip \
    --without-mingle \
    --without-heartbeat || echo "WARNING: Celery worker exited; web service continues running."
) &

echo "==> Starting Daphne ASGI server on port ${PORT:-8000}..."
cd backend
exec daphne -b 0.0.0.0 -p "${PORT:-8000}" config.asgi:application
