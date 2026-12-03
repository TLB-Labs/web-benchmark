import os

INSTALLED_APPS = ["records"]
DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": os.environ["PGDATABASE"],
    "USER": "postgres",
    "PASSWORD": "prototype",
    "HOST": "postgres",
}}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
SECRET_KEY = "local-prototype"
USE_TZ = True
TIME_ZONE = "UTC"
