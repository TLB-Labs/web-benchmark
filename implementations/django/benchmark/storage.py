import logging
import os
from functools import cache

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from django.http import StreamingHttpResponse

from .problems import Problem


LOGGER = logging.getLogger(__name__)
CHUNK_SIZE = 128 * 1024


@cache
def object_store(*, read_timeout=10, connect_timeout=3):
    return boto3.client(
        "s3",
        endpoint_url=os.environ["WB_S3_ENDPOINT"],
        region_name=os.environ["WB_S3_REGION"],
        aws_access_key_id=os.environ["WB_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["WB_S3_SECRET_ACCESS_KEY"],
        config=Config(
            connect_timeout=connect_timeout, read_timeout=read_timeout, retries={"total_max_attempts": 1},
            s3={"addressing_style": "path" if os.environ["WB_S3_FORCE_PATH_STYLE"] == "true" else "auto"},
        ),
    )


def bucket():
    return os.environ["WB_S3_BUCKET"]


def put_object(key, file, size, media_type, *, read_timeout=10):
    object_store(read_timeout=read_timeout).put_object(
        Bucket=bucket(), Key=key, Body=file, ContentLength=size, ContentType=media_type,
    )


def delete_object(key):
    object_store(read_timeout=125).delete_object(Bucket=bucket(), Key=key)


class ObjectStream:
    def __init__(self, body):
        self.body = body

    def __iter__(self):
        try:
            yield from self.body.iter_chunks(CHUNK_SIZE)
        except (BotoCoreError, OSError) as exc:
            LOGGER.warning("Object stream interrupted", extra={"error_type": type(exc).__name__})
        finally:
            self.close()

    def close(self):
        self.body.close()


def stream_object(key, media_type, disposition, *, expected_size=None):
    try:
        obj = object_store().get_object(Bucket=bucket(), Key=key)
    except (ClientError, BotoCoreError) as exc:
        raise Problem("service_unavailable") from exc
    if expected_size is not None and obj["ContentLength"] != expected_size:
        obj["Body"].close()
        raise Problem("service_unavailable")

    return StreamingHttpResponse(
        ObjectStream(obj["Body"]), content_type=media_type,
        headers={"Content-Disposition": disposition, "Content-Length": str(obj["ContentLength"])},
    )
