import logging
import os
from functools import cache

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from django.db import InterfaceError, OperationalError, connection
from django.http import HttpResponse
from django.views.decorators.http import require_GET
from psycopg_pool import PoolTimeout, TooManyRequests

from .problems import django_problem


LOGGER = logging.getLogger(__name__)


@cache
def object_store():
    return boto3.client(
        "s3",
        endpoint_url=os.environ["WB_S3_ENDPOINT"],
        region_name=os.environ["WB_S3_REGION"],
        aws_access_key_id=os.environ["WB_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["WB_S3_SECRET_ACCESS_KEY"],
        config=Config(
            connect_timeout=1, read_timeout=1, retries={"total_max_attempts": 1},
            s3={"addressing_style": "path" if os.environ["WB_S3_FORCE_PATH_STYLE"] == "true" else "auto"},
        ),
    )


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
        object_store().head_bucket(Bucket=os.environ["WB_S3_BUCKET"])
    except (InterfaceError, OperationalError, PoolTimeout, TooManyRequests, BotoCoreError, ClientError) as exc:
        LOGGER.warning("Readiness dependency unavailable",
                       extra={"event": "readiness_dependency_unavailable", "error_type": type(exc).__name__})
        return django_problem("service_unavailable")
    return live(request)
