from functools import cache
import logging
from os import environ

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Response
from sqlalchemy import text
from sqlalchemy.exc import InterfaceError, OperationalError, TimeoutError

from .db import engine
from .problems import Problem


router = APIRouter()
logger = logging.getLogger(__name__)


@cache
def object_store():
    return boto3.client(
        "s3",
        endpoint_url=environ["WB_S3_ENDPOINT"],
        region_name=environ["WB_S3_REGION"],
        aws_access_key_id=environ["WB_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=environ["WB_S3_SECRET_ACCESS_KEY"],
        config=Config(
            connect_timeout=1,
            read_timeout=1,
            retries={"total_max_attempts": 1},
            s3={"addressing_style": "path" if environ["WB_S3_FORCE_PATH_STYLE"] == "true" else "auto"},
        ),
    )


@router.get("/_bench/live", status_code=204, include_in_schema=False)
def live():
    return Response(status_code=204)


@router.get("/_bench/ready", status_code=204, include_in_schema=False)
def ready():
    try:
        with engine().connect() as connection:
            connection.execute(text("SELECT 1"))
        object_store().head_bucket(Bucket=environ["WB_S3_BUCKET"])
    except (InterfaceError, OperationalError, TimeoutError, BotoCoreError, ClientError) as exc:
        logger.warning("Readiness dependency unavailable", extra={"error_type": type(exc).__name__})
        raise Problem("service_unavailable") from None
    return Response(status_code=204)
