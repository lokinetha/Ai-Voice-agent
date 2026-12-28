#!/bin/sh
# Starts the application: wait for the database, migrate it, then hand over to uvicorn.
set -eu

python /app/docker/wait_for_db.py
alembic -c /app/backend/alembic.ini upgrade head

# X-Forwarded-* is only believed from a proxy the operator named: anyone could send it.
if [ -n "${TRUSTED_PROXY_IPS:-}" ]; then
    set -- --proxy-headers --forwarded-allow-ips "$TRUSTED_PROXY_IPS"
else
    set -- --no-proxy-headers
fi

# One worker: the speech models, background jobs and rate limits live in the process.
exec uvicorn app.main:create_app --factory \
    --host 0.0.0.0 --port 8000 --workers 1 \
    --ws-max-size 4194304 --ws-ping-interval 20 --ws-ping-timeout 20 \
    --timeout-graceful-shutdown 20 --no-server-header \
    "$@"
