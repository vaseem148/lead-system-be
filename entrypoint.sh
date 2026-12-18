#!/bin/sh
# Only the backend service sets RUN_MIGRATIONS=1, so database changes are applied once, before the API starts.
set -e
if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
    python manage.py migrate --noinput
fi
exec "$@"
