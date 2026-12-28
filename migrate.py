"""Dedicated migration/seed entrypoint (NEVER imported by gunicorn or celery workers).

Allows `flask --app migrate.py db upgrade` and `flask --app migrate.py seed` to run using the
migration owner role while the web server and background jobs strictly refuse superuser/BYPASSRLS roles.
"""
from app import create_app

app = create_app({"_MIGRATION_MODE": True})
