"""Settings. Every value that changes between the laptop and the server comes from .env (see .env.example)."""
import os
import sys
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env(name, default=""):
    return (os.environ.get(name) or default).strip()


def env_list(name, default=""):
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


DEBUG = env("DJANGO_DEBUG", "0") == "1"

SECRET_KEY = env("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("Set DJANGO_SECRET_KEY in .env (or DJANGO_DEBUG=1 on your own computer).")
    SECRET_KEY = "local-development-only-not-for-the-server"

# Access tokens and webhook secrets are encrypted in the database with this key. If it changes, the saved
# connection secrets cannot be read any more and have to be entered again.
ENCRYPTION_KEY = env("LEADS_ENCRYPTION_KEY", SECRET_KEY)

# The address the outside world uses. Webhook addresses shown on the Connections page are built from it.
PUBLIC_URL = env("PUBLIC_URL", "http://localhost:5180").rstrip("/")

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]")
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS", PUBLIC_URL)
if DEBUG:
    CSRF_TRUSTED_ORIGINS += ["http://localhost:5180", "http://127.0.0.1:5180"]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "rest_framework",
    "accounts",
    "leads",
    "ads",
    "connections",
]

MIDDLEWARE = [
    "leadsys.middleware.no_store",
    "leadsys.middleware.visitor_address",
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.gzip.GZipMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "leadsys.urls"
WSGI_APPLICATION = "leadsys.wsgi.application"
APPEND_SLASH = False

DATABASES = {"default": dj_database_url.config(default=f"sqlite:///{(BASE_DIR / 'db.sqlite3').as_posix()}")}
if DATABASES["default"]["ENGINE"].endswith("sqlite3"):
    # The web server and the worker write at the same time, so SQLite needs WAL and a wait instead of an error.
    DATABASES["default"]["OPTIONS"] = {
        "timeout": 20,
        "transaction_mode": "IMMEDIATE",
        "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
    }
else:
    DATABASES["default"]["CONN_MAX_AGE"] = 60

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-in"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = False
USE_TZ = True

# Own cookie names: the other company apps also run on localhost and would overwrite the default names.
SESSION_COOKIE_NAME = "leads_session"
CSRF_COOKIE_NAME = "leads_csrf"
SESSION_COOKIE_AGE = 14 * 24 * 3600
SESSION_SAVE_EVERY_REQUEST = False
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = not DEBUG
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

DATA_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024

# With the web app on Vercel, the proxy in front of Django sees Vercel's address and not the visitor's.
# Then set this to X-Vercel-Forwarded-For: the header in which Vercel names the visitor.
VISITOR_HEADER = env("VISITOR_HEADER")

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["accounts.auth.SessionAuth"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_THROTTLE_RATES": {
        "login": "10/min",
        "login_name": "60/hour",
        "website_form": "20/min",
        "redeem": "20/min",
        "contact": "90/hour",
        "claude": "120/min",
    },
    # Number of proxies in front of Django, so limits count the visitor's address and not the proxy's.
    "NUM_PROXIES": int(env("NUM_PROXIES", "0")),
}

META_GRAPH_VERSION = env("META_GRAPH_VERSION", "v26.0")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"leads": {"handlers": ["console"], "level": "INFO"}},
}

if "test" in sys.argv:
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # fast, for tests only
