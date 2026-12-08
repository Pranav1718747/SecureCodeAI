"""Django settings for SecureCode AI project.

Generated for Django 4.2.x.
"""

import os
from pathlib import Path
from datetime import timedelta
from .logging import LOGGING

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

import sys
sys.path.append(str(BASE_DIR.parent))

# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/4.2/howto/deployment/checklist/
from django.core.exceptions import ImproperlyConfigured

DEBUG = os.environ.get("DEBUG", "False").lower() == "true"
TESTING = 'test' in sys.argv or 'pytest' in sys.modules or os.environ.get("CI") == "true"
_COLLECTING_STATIC = 'collectstatic' in sys.argv

if not DEBUG and not _COLLECTING_STATIC:
    SECRET_KEY = os.environ.get("SECRET_KEY")
    if not SECRET_KEY:
        raise ImproperlyConfigured("SECRET_KEY environment variable is missing in production. Do NOT use default keys.")
else:
    SECRET_KEY = os.environ.get("SECRET_KEY", "insecure-default-key-for-dev")

ALLOWED_HOSTS = [
    h.strip()
    for h in (
        os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1,backend")
        if DEBUG
        else os.environ.get("ALLOWED_HOSTS", "")
    ).split(",")
    if h.strip()
]
_render_hostname = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
if _render_hostname and _render_hostname not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(_render_hostname)
if not DEBUG and not _COLLECTING_STATIC and not ALLOWED_HOSTS:
    raise ImproperlyConfigured("ALLOWED_HOSTS is required in production.")


# Application definition

INSTALLED_APPS = [
    'daphne',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    
    # Third-party apps
    'rest_framework',
    'rest_framework_simplejwt.token_blacklist',
    'corsheaders',
    'django_filters',
    'drf_spectacular',
    'channels',
    
    # Local domain apps
    'accounts.apps.AccountsConfig',
    'core.apps.CoreConfig',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'core.middleware.TenantContextMiddleware',
    'core.middleware.AuditLoggingMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'


# Database
# https://docs.djangoproject.com/en/4.2/ref/settings/#databases

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}
# Override with DATABASE_URL or POSTGRES_DB if present
_database_url = os.environ.get("DATABASE_URL", "").strip()
if _database_url:
    try:
        import dj_database_url
    except ImportError as exc:
        raise ImproperlyConfigured(
            "dj-database-url is required when DATABASE_URL is set."
        ) from exc

    from urllib.parse import urlparse

    _parsed_db = urlparse(_database_url)
    _db_scheme = (_parsed_db.scheme or "").lower()
    if not _db_scheme:
        raise ImproperlyConfigured(
            "DATABASE_URL is malformed; missing scheme (e.g. postgresql://...)."
        )

    if _db_scheme.startswith("sqlite"):
        DATABASES['default'] = dj_database_url.parse(_database_url)
    else:
        if not _parsed_db.hostname:
            raise ImproperlyConfigured(
                "DATABASE_URL is malformed; expected postgres://<user>:<password>@<host>:<port>/<dbname>."
            )

        # Render external Postgres hostnames (*.render.com) require TLS unless sslmode is already set.
        _explicit_ssl = "sslmode=" in _database_url.lower()
        _force_ssl = (
            os.environ.get("DB_SSL_REQUIRE", "").lower() == "true"
            or (_parsed_db.hostname or "").endswith(".render.com")
        )
        _db_config = dj_database_url.parse(
            _database_url,
            conn_max_age=600,
            conn_health_checks=True,
            ssl_require=(_force_ssl and not _explicit_ssl),
        )
        _db_options = dict(_db_config.get("OPTIONS") or {})
        _db_options.setdefault("connect_timeout", int(os.environ.get("DB_CONNECT_TIMEOUT", "10")))
        _db_config["OPTIONS"] = _db_options
        DATABASES['default'] = _db_config
elif os.environ.get("POSTGRES_DB"):
    DATABASES['default'] = {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ.get("POSTGRES_DB"),
        'USER': os.environ.get("POSTGRES_USER"),
        'PASSWORD': os.environ.get("POSTGRES_PASSWORD", ""),
        'HOST': os.environ.get("POSTGRES_HOST", "localhost"),
        'PORT': os.environ.get("POSTGRES_PORT", "5432"),
        'CONN_MAX_AGE': 600,
        'CONN_HEALTH_CHECKS': True,
        'OPTIONS': {
            'connect_timeout': int(os.environ.get("DB_CONNECT_TIMEOUT", "10")),
        },
    }
elif not DEBUG and not TESTING and not _COLLECTING_STATIC:
    raise ImproperlyConfigured(
        "DATABASE_URL (or POSTGRES_DB) environment variable is required when DEBUG=False."
    )


# Password validation
# https://docs.djangoproject.com/en/4.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
]

AUTH_USER_MODEL = 'accounts.User'

# Internationalization
# https://docs.djangoproject.com/en/4.2/topics/i18n/

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/4.2/howto/static-files/

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
MEDIA_URL = 'media/'
MEDIA_ROOT = BASE_DIR / 'media'

# Default primary key field type
# https://docs.djangoproject.com/en/4.2/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# --- REST Framework ---
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 20,
    'DEFAULT_FILTER_BACKENDS': (
        'django_filters.rest_framework.DjangoFilterBackend',
        'rest_framework.filters.SearchFilter',
        'rest_framework.filters.OrderingFilter',
    ),
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    'DEFAULT_RENDERER_CLASSES': (
        'rest_framework.renderers.JSONRenderer',
    ),
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle'
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': '10/hour',
        'user': '1000/day',
        'scan': '5/minute',
        'auth_login': '10/minute',
        'auth_register': '10/hour',
        'auth_password_reset': '5/hour',
        'auth_verify_resend': '5/hour',
    },
    'EXCEPTION_HANDLER': 'core.exceptions.custom_exception_handler',
}

# --- Simple JWT ---
SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=30),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'AUTH_HEADER_TYPES': ('Bearer',),
}

# --- Cookie, CSRF & Email Infrastructure ---
CORS_ALLOW_CREDENTIALS = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SAMESITE = 'Lax'

EMAIL_HOST = os.environ.get("EMAIL_HOST", "").strip()
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "True").lower() == "true"
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "").strip()
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "noreply@securecode-ai.com")
EMAIL_CONFIGURED = bool(EMAIL_HOST and EMAIL_HOST_USER and EMAIL_HOST_PASSWORD)
if EMAIL_CONFIGURED:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend" if DEBUG else "django.core.mail.backends.dummy.EmailBackend"

REQUIRE_EMAIL_VERIFICATION = os.environ.get(
    "REQUIRE_EMAIL_VERIFICATION",
    "True" if EMAIL_CONFIGURED else "False"
).lower() == "true"

FRONTEND_URL = os.environ.get(
    "FRONTEND_URL",
    "https://securecode-frontend.onrender.com" if not DEBUG else "http://localhost:3000"
).rstrip("/")

# --- CORS ---
CORS_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get(
        "CORS_ALLOWED_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000" if DEBUG else ""
    ).split(",")
    if origin.strip()
]
if not DEBUG and not _COLLECTING_STATIC and not CORS_ALLOWED_ORIGINS:
    raise ImproperlyConfigured("CORS_ALLOWED_ORIGINS is required in production.")
CSRF_TRUSTED_ORIGINS = [origin for origin in CORS_ALLOWED_ORIGINS if origin.startswith("http")]

# --- Redis & Celery (Kept independent from Django LocMemCache throttling) ---
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0").strip()
if not DEBUG and not TESTING and not _COLLECTING_STATIC:
    if not REDIS_URL or not REDIS_URL.startswith(("redis://", "rediss://")):
        raise ImproperlyConfigured("REDIS_URL environment variable must be a valid redis:// or rediss:// URL in production.")

# Validate AI provider configuration safely without logging secrets
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "openrouter").strip().lower()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.environ.get(
    "OPENROUTER_MODEL",
    os.environ.get("OPENROUTER_MODEL_ID", os.environ.get("LLM_MODEL_ID", "openai/gpt-4o-mini")),
).strip()
GROQ_MODEL = os.environ.get("GROQ_MODEL", os.environ.get("LLM_MODEL_ID", "qwen/qwen3.8-27b")).strip()
if not DEBUG and not TESTING and not _COLLECTING_STATIC:
    import logging as _stdlib_logging
    if LLM_PROVIDER == "openrouter" and not OPENROUTER_API_KEY:
        _stdlib_logging.getLogger(__name__).warning(
            "STARTUP WARNING: LLM_PROVIDER=openrouter but OPENROUTER_API_KEY is missing; scans will retain deterministic findings and mark AI analysis unavailable."
        )
    elif LLM_PROVIDER == "groq" and not GROQ_API_KEY:
        _stdlib_logging.getLogger(__name__).warning(
            "STARTUP WARNING: LLM_PROVIDER=groq but GROQ_API_KEY is missing; scans will retain deterministic findings and mark AI analysis unavailable."
        )
    elif not GROQ_API_KEY and not OPENROUTER_API_KEY:
        _stdlib_logging.getLogger(__name__).warning(
            "STARTUP WARNING: Neither OPENROUTER_API_KEY nor GROQ_API_KEY is set; scans will retain deterministic findings and mark AI analysis unavailable."
        )
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", REDIS_URL)
CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", REDIS_URL)
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_WORKER_MAX_TASKS_PER_CHILD = 20
CELERY_WORKER_MAX_MEMORY_PER_CHILD = 220000  # ~220 MB cap for 512 MB Render instance
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_TASK_TRACK_STARTED = True
CELERY_RESULT_EXPIRES = 3600
CELERY_TASK_SOFT_TIME_LIMIT = 300
CELERY_TASK_TIME_LIMIT = 360

if CELERY_BROKER_URL.startswith("rediss://"):
    import ssl
    CELERY_BROKER_USE_SSL = {"ssl_cert_reqs": ssl.CERT_NONE}
if CELERY_RESULT_BACKEND.startswith("rediss://"):
    import ssl
    CELERY_REDIS_BACKEND_USE_SSL = {"ssl_cert_reqs": ssl.CERT_NONE}

# --- Cache ---
# LocMemCache avoids Redis network RTT on DRF throttling in single-process 512 MB deployments.
# Set USE_REDIS_CACHE=True when scaling horizontally across multiple web workers.
if os.environ.get("USE_REDIS_CACHE", "False").lower() == "true" and REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "securecode-ai-cache",
            "OPTIONS": {
                "MAX_ENTRIES": 5000,
            },
        }
    }


# --- Spectacular (Swagger/OpenAPI) ---
SPECTACULAR_SETTINGS = {
    'TITLE': 'SecureCode AI Enterprise API',
    'DESCRIPTION': 'RESTful API and WebSockets for multi-agent code analysis.',
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
}

# --- AWS Configuration ---
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
AWS_BEDROCK_MODEL_ID = os.environ.get("AWS_BEDROCK_MODEL_ID", "anthropic.claude-3-5-sonnet-20240620-v1:0")
S3_BUCKET_NAME = os.environ.get("S3_BUCKET_NAME", "securecodeai-artifacts-bucket")
AWS_SAGEMAKER_ENDPOINT = os.environ.get("AWS_SAGEMAKER_ENDPOINT", "securecodeai-qlora-endpoint")

# Attach logging dict
LOGGING = LOGGING

ASGI_APPLICATION = 'config.asgi.application'

CHANNEL_LAYERS = {
    'default': {
        'BACKEND': 'channels_redis.core.RedisChannelLayer',
        'CONFIG': {
            'hosts': [REDIS_URL],
        },
    },
}

# In-memory fallbacks during tests or CI without Redis
if TESTING:
    CHANNEL_LAYERS = {
        'default': {
            'BACKEND': 'channels.layers.InMemoryChannelLayer',
        },
    }
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        }
    }

