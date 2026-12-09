import os

from psycopg.conninfo import conninfo_to_dict


SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = False
ALLOWED_HOSTS = ["entry", "127.0.0.1", "localhost"]
ROOT_URLCONF = "benchmark.urls"
WSGI_APPLICATION = "benchmark.wsgi.application"

INSTALLED_APPS = ["rest_framework", "directory", "work", "jobs"]
MIDDLEWARE = ["benchmark.middleware.RequestContextMiddleware"]
APPEND_SLASH = False
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"

database = conninfo_to_dict(os.environ["WB_DATABASE_URL"])
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": database["dbname"],
        "USER": database["user"],
        "PASSWORD": database["password"],
        "HOST": database["host"],
        "PORT": database["port"],
        "CONN_MAX_AGE": 0,
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {
            "connect_timeout": 3,
            "pool": {
                "min_size": 0,
                "max_size": int(os.environ.get("DJANGO_DB_POOL_MAX_SIZE", "1")),
                "timeout": 3,
                "max_waiting": 8,
                "max_idle": 300,
                "max_lifetime": 3600,
            },
        },
    }
}

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["directory.authentication.BearerAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PARSER_CLASSES": ["benchmark.wire.StrictJSONParser"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_CONTENT_NEGOTIATION_CLASS": "benchmark.wire.JSONNegotiation",
    "EXCEPTION_HANDLER": "benchmark.problems.exception_handler",
    "UNAUTHENTICATED_USER": None,
    "URL_FORMAT_OVERRIDE": None,
    "COMPACT_JSON": True,
    "UNICODE_JSON": True,
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"operational": {"()": "benchmark.logging.OperationalFormatter"}},
    "filters": {"unhandled_request_error": {"()": "benchmark.logging.UnhandledRequestError"}},
    "handlers": {"stderr": {"class": "logging.StreamHandler", "formatter": "operational"}},
    "root": {"handlers": ["stderr"], "level": "INFO"},
    "loggers": {
        "django": {"handlers": ["stderr"], "level": "INFO", "propagate": False},
        "django.db.backends": {"level": "WARNING"},
        "django.request": {"level": "ERROR", "filters": ["unhandled_request_error"]},
    },
}
