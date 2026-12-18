#!/bin/sh
set -e
# RUN_MIGRATIONS=1: apply database changes once, before the API starts.
if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
    python manage.py migrate --noinput
fi
# RUN_WORKER=1: run the worker beside the API in this container, and start it again if it stops (Dokploy).
# docker-compose.yml leaves this off, because there the worker is a service of its own.
if [ "${RUN_WORKER:-0}" = "1" ]; then
    (while true; do python manage.py worker || true; sleep 5; done) &
fi
exec "$@"
