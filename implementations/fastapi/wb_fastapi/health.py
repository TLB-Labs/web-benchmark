import logging

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Response
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import InterfaceError, OperationalError, TimeoutError

from .db import engine
from .jobs.broker import redis_client
from .problems import Problem
from .storage import bucket, object_store


router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/_bench/live", status_code=204, include_in_schema=False)
def live():
    return Response(status_code=204)


@router.get("/_bench/ready", status_code=204, include_in_schema=False)
def ready():
    try:
        with engine().connect() as connection:
            connection.execute(text("SELECT 1"))
        object_store(connect_timeout=1, read_timeout=1).head_bucket(Bucket=bucket())
        with redis_client() as redis:
            redis.ping()
    except (InterfaceError, OperationalError, TimeoutError, BotoCoreError, ClientError, RedisError) as exc:
        logger.warning("Readiness dependency unavailable", extra={"error_type": type(exc).__name__})
        raise Problem("service_unavailable") from None
    return Response(status_code=204)
