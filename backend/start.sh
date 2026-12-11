#!/usr/bin/env bash
# Exit immediately if any command fails
set -e

echo "Running database migrations..."
python manage.py migrate
echo "Creating the shared cache table (rate limits)..."
python manage.py createcachetable
echo "Purging expired location data..."
python manage.py purge_location_data

echo "Starting Gunicorn server..."
# --preload loads the app (and trains the risk model) once before forking workers.
gunicorn safeher_ai.wsgi:application --preload --bind 0.0.0.0:$PORT
