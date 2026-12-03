import logging

from botocore.exceptions import BotoCoreError, ClientError
from django.db import InterfaceError, OperationalError, connection
from django.http import HttpResponse
from django.views.decorators.http import require_GET
from psycopg_pool import PoolTimeout, TooManyRequests

from .problems import django_problem
from .storage import bucket, object_store


LOGGER = logging.getLogger(__name__)


@require_GET
def live(request):
    response = HttpResponse(status=204)
    del response["Content-Type"]
    return response


@require_GET
def ready(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        object_store(read_timeout=1, connect_timeout=1).head_bucket(Bucket=bucket())
    except (InterfaceError, OperationalError, PoolTimeout, TooManyRequests, BotoCoreError, ClientError) as exc:
        LOGGER.warning("Readiness dependency unavailable",
                       extra={"event": "readiness_dependency_unavailable", "error_type": type(exc).__name__})
        return django_problem("service_unavailable")
    return live(request)
