"""Minimal Django settings: no ORM, no sessions. Reads the bot's SQLite file read-only."""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)   # nothing is signed; value is irrelevant
DEBUG = False
ALLOWED_HOSTS = ["*"]            # LAN service, protected by DASHBOARD_PASSWORD (see board.middleware)
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
DATABASES = {}
INSTALLED_APPS = ["django.contrib.staticfiles", "board"]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "board.middleware.BasicAuthMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": []},
}]
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
USE_TZ = True

# Dashboard settings (from the compose `environment:`, never the bot's .env)
DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
DB_PATH = os.environ.get("DB_PATH", "/data/finagent.db")
REPORT_DIR = os.environ.get("REPORT_DIR", "/reports")
DISPLAY_TZ = os.environ.get("TIMEZONE", "Asia/Manila")
