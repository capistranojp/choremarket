#!/bin/bash
# Start script for the free Render deployment. Render's free plan has no pre-deploy step or shell, so setup runs here each time the app wakes.
set -e
python manage.py migrate --noinput
if [ "$SEED_DEMO" = "1" ]; then python manage.py seed; fi          # demo categories, providers and a client (idempotent)
python manage.py createsuperuser --noinput || true                 # needs DJANGO_SUPERUSER_USERNAME/_PASSWORD/_EMAIL; harmless if the admin already exists
exec gunicorn config.wsgi --bind "0.0.0.0:${PORT:-10000}" --workers 2
