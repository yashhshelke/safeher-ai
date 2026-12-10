from pathlib import Path
import os
import sys
from django.core.exceptions import ImproperlyConfigured
import dj_database_url
from datetime import timedelta

BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env file if present (development convenience)
try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except ImportError:
    pass  # python-dotenv not installed - use real env vars

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = os.getenv("DJANGO_DEBUG", "1") == "1"


def _env_list(name):
    """Return a comma-separated environment variable as a list of non-empty strings."""
    return [item.strip() for item in os.getenv(name, "").split(",") if item.strip()]


# Render sets RENDER=true on every hosted service. Debug mode there would expose
# settings and tracebacks, so refuse to start instead of running unsafely.
if DEBUG and os.getenv("RENDER"):
    raise ImproperlyConfigured("DJANGO_DEBUG must be 0 on a hosted (Render) service.")

# -- Secret key ----------------------------------------------------------------
# The development fallback is never used when DJANGO_DEBUG=0.
_DEV_SECRET_KEY = "unsafe-development-secret-key"
_MIN_SECRET_KEY_LENGTH = 32
_MIN_SECRET_KEY_UNIQUE_CHARS = 12


def _is_weak_secret_key(key):
    """Cheap sanity checks that catch placeholders and obviously repetitive keys.

    Passing them does not prove a key is strong. Generate keys with a CSPRNG,
    for example `python -c "import secrets; print(secrets.token_urlsafe(50))"`.
    """
    return (
        key == _DEV_SECRET_KEY
        or key.startswith("django-insecure-")
        or len(key) < _MIN_SECRET_KEY_LENGTH
        or len(set(key)) < _MIN_SECRET_KEY_UNIQUE_CHARS
    )


SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "")
if DEBUG:
    SECRET_KEY = SECRET_KEY or _DEV_SECRET_KEY
elif _is_weak_secret_key(SECRET_KEY):
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY is missing or weak. When DJANGO_DEBUG=0 it must be a "
        "randomly generated value (see README: Generating a secret key)."
    )

# -- Hosts and CORS ------------------------------------------------------------
# Production: set DJANGO_ALLOWED_HOSTS and CORS_ALLOWED_ORIGINS (comma-separated).
# Render exposes the service hostname as RENDER_EXTERNAL_HOSTNAME.
ALLOWED_HOSTS = _env_list("DJANGO_ALLOWED_HOSTS")
if os.getenv("RENDER_EXTERNAL_HOSTNAME"):
    ALLOWED_HOSTS.append(os.environ["RENDER_EXTERNAL_HOSTNAME"])
CORS_ALLOWED_ORIGINS = _env_list("CORS_ALLOWED_ORIGINS")
if DEBUG:
    ALLOWED_HOSTS += ["localhost", "127.0.0.1", "[::1]"]
    CORS_ALLOWED_ORIGINS += [
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
else:
    _missing = [
        name
        for name, value in (
            ("DJANGO_ALLOWED_HOSTS", ALLOWED_HOSTS),
            ("CORS_ALLOWED_ORIGINS", CORS_ALLOWED_ORIGINS),
        )
        if not value
    ]
    if _missing:
        raise ImproperlyConfigured(
            "Required when DJANGO_DEBUG=0: " + ", ".join(_missing) + "."
        )

# -- HTTPS ---------------------------------------------------------------------
# Applies only in production. Render terminates TLS at its proxy and forwards the
# original scheme in X-Forwarded-Proto, so that header is trusted there (or when
# DJANGO_BEHIND_PROXY=1). Each setting can be overridden through the environment.
if not DEBUG:
    if os.getenv("RENDER") or os.getenv("DJANGO_BEHIND_PROXY") == "1":
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = os.getenv("DJANGO_SECURE_SSL_REDIRECT", "1") == "1"
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    # One hour by default. Raise it (for example to 31536000) once HTTPS is confirmed
    # to work everywhere, because browsers cache HSTS and it is hard to undo.
    SECURE_HSTS_SECONDS = int(os.getenv("DJANGO_SECURE_HSTS_SECONDS", "3600"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = os.getenv("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", "0") == "1"
    SECURE_HSTS_PRELOAD = os.getenv("DJANGO_SECURE_HSTS_PRELOAD", "0") == "1"
    # Subdomain coverage and preloading are left off on purpose: the API runs on a
    # platform-owned domain, so those decisions belong to the domain owner. Opt in with the
    # two variables above, which also removes the matching entries below.
    SILENCED_SYSTEM_CHECKS = []
    if not SECURE_HSTS_INCLUDE_SUBDOMAINS:
        SILENCED_SYSTEM_CHECKS.append("security.W005")
    if not SECURE_HSTS_PRELOAD:
        SILENCED_SYSTEM_CHECKS.append("security.W021")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "tracking",
    "accounts",
    "agents",
    "alerts",
    "routes",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "safeher_ai.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "safeher_ai.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        # Take the write lock up front and wait for it, so concurrent requests queue
        # instead of failing with "database is locked".
        "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 20},
        # Tests use a file database so threaded tests get real, separate connections.
        "TEST": {"NAME": BASE_DIR / "test_db.sqlite3"},
    }
}

# Use PostgreSQL on Render if DATABASE_URL is set
if os.getenv("DATABASE_URL"):
    DATABASES["default"] = dj_database_url.config(conn_max_age=600)

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"

EMAIL_BACKEND = os.getenv(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend"
    if not os.getenv("EMAIL_HOST_USER") or not os.getenv("EMAIL_HOST_PASSWORD")
    else "django.core.mail.backends.smtp.EmailBackend",
)
EMAIL_HOST = os.getenv("EMAIL_HOST", "smtp.gmail.com")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "1") == "1"
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", EMAIL_HOST_USER or "no-reply@safeher.local")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "accounts.User"


# -- REST Framework ------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
    # Private by default. Public endpoints (register, login, token refresh,
    # maps status) opt out explicitly with @permission_classes([AllowAny]).
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
}

# -- Rate limiting and shared cache ---------------------------------------------
# Throttle counters are stored in the default cache. In production that is a
# database-backed cache shared by every worker (create it with `createcachetable`,
# which start.sh does). Development and tests use per-process memory.
TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"
SAFEHER_THROTTLING_ENABLED = not TESTING and os.getenv("SAFEHER_THROTTLING_ENABLED", "1") == "1"
SAFEHER_THROTTLE_RATES = {
    "login_ip": os.getenv("THROTTLE_LOGIN_IP", "20/min"),
    "login_user": os.getenv("THROTTLE_LOGIN_USER", "8/min"),
    "register_ip": os.getenv("THROTTLE_REGISTER_IP", "10/hour"),
    "refresh_ip": os.getenv("THROTTLE_REFRESH_IP", "60/min"),
    "expensive": os.getenv("THROTTLE_EXPENSIVE", "240/min"),
    "maps": os.getenv("THROTTLE_MAPS", "60/min"),
    # A ceiling against abuse only. Repeated SOS taps are de-duplicated, not throttled.
    "sos": os.getenv("THROTTLE_SOS", "120/hour"),
}
# A second SOS from the same user inside this window reuses the active alert instead
# of notifying contacts again. The alert's location is still updated.
SAFEHER_SOS_DEDUP_SECONDS = int(os.getenv("SAFEHER_SOS_DEDUP_SECONDS", "60"))
# Number of trusted reverse proxies in front of the app. DRF uses it to pick the real
# client address from X-Forwarded-For, so a client cannot dodge limits by forging it.
REST_FRAMEWORK["NUM_PROXIES"] = int(
    os.getenv("DJANGO_NUM_PROXIES", "1" if (os.getenv("RENDER") or os.getenv("DJANGO_BEHIND_PROXY") == "1") else "0")
)
REST_FRAMEWORK["EXCEPTION_HANDLER"] = "safeher_ai.throttling.exception_handler"

if TESTING or DEBUG:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "safeher_cache",
            "OPTIONS": {"MAX_ENTRIES": 100000, "CULL_FREQUENCY": 10},
        }
    }


# -- JWT -----------------------------------------------------------------------

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(hours=2),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

# -- Google Maps ---------------------------------------------------------------
GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")

# -- SafeHer AI Config ---------------------------------------------------------
SAFEHER_RISK_ALERT_THRESHOLD = 70
SAFEHER_VOICE_KEYWORDS = ["help", "save me", "emergency", "danger", "sos", "bachao", "madad"]
SAFEHER_MAX_LOCATION_HISTORY = 500

# -- Location data retention -------------------------------------------------------
# A tracking snapshot older than STALE_SECONDS is reported as stale (last known
# location, not live). Snapshots older than RETENTION_HOURS are ignored and purged.
# Stored location logs and risk analyses are purged after LOCATION_RETENTION_DAYS.
# Run `python manage.py purge_location_data` regularly (start.sh runs it on boot).
SAFEHER_TRACKING_STALE_SECONDS = int(os.getenv("SAFEHER_TRACKING_STALE_SECONDS", "120"))
SAFEHER_TRACKING_RETENTION_HOURS = int(os.getenv("SAFEHER_TRACKING_RETENTION_HOURS", "24"))
SAFEHER_LOCATION_RETENTION_DAYS = int(os.getenv("SAFEHER_LOCATION_RETENTION_DAYS", "30"))

# Mumbai-focused safe zones (fallback when Google Places API is unavailable)
SAFEHER_SAFE_ZONES = [
    {"label": "CST Police Station", "latitude": 18.9400, "longitude": 72.8350, "radius_m": 200},
    {"label": "KEM Hospital", "latitude": 18.9920, "longitude": 72.8400, "radius_m": 200},
    {"label": "Lilavati Hospital", "latitude": 19.0510, "longitude": 72.8283, "radius_m": 200},
    {"label": "Mumbai Central Railway Station", "latitude": 18.9691, "longitude": 72.8191, "radius_m": 300},
    {"label": "Chhatrapati Shivaji Maharaj Terminus", "latitude": 18.9401, "longitude": 72.8353, "radius_m": 300},
    {"label": "Colaba Police Station", "latitude": 18.9225, "longitude": 72.8323, "radius_m": 200},
    {"label": "Cooper Hospital", "latitude": 19.1076, "longitude": 72.8388, "radius_m": 200},
    {"label": "Dadar Railway Station", "latitude": 19.0178, "longitude": 72.8437, "radius_m": 300},
]
