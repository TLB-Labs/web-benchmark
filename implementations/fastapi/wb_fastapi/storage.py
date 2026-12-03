from functools import cache
from os import environ

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi.responses import StreamingResponse

from .problems import Problem


STORAGE_ERRORS = (BotoCoreError, ClientError)
CHUNK_BYTES = 128 * 1024


@cache
def object_store(*, connect_timeout=2, read_timeout=10):
    return boto3.client(
        "s3",
        endpoint_url=environ["WB_S3_ENDPOINT"],
        region_name=environ["WB_S3_REGION"],
        aws_access_key_id=environ["WB_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=environ["WB_S3_SECRET_ACCESS_KEY"],
        config=Config(
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            retries={"total_max_attempts": 1},
            s3={"addressing_style": "path" if environ["WB_S3_FORCE_PATH_STYLE"] == "true" else "auto"},
        ),
    )


def bucket() -> str:
    return environ["WB_S3_BUCKET"]


def put_object(key, file, size, media_type, *, read_timeout=10):
    object_store(read_timeout=read_timeout).put_object(
        Bucket=bucket(), Key=key, Body=file, ContentLength=size, ContentType=media_type,
    )


def delete_object(key, *, read_timeout):
    try:
        object_store(read_timeout=read_timeout).delete_object(Bucket=bucket(), Key=key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in {"NoSuchKey", "404"}:
            raise


class ObjectResponse(StreamingResponse):
    def __init__(self, obj, media_type, disposition):
        self.body = obj["Body"]
        super().__init__(self.body.iter_chunks(CHUNK_BYTES), headers={
            "Content-Type": media_type,
            "Content-Disposition": disposition,
            "Content-Length": str(obj["ContentLength"]),
        })

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.body.close()


def stream_object(key, media_type, disposition, *, expected_size=None):
    try:
        obj = object_store().get_object(Bucket=bucket(), Key=key)
    except STORAGE_ERRORS:
        raise Problem("service_unavailable") from None
    if expected_size is not None and obj["ContentLength"] != expected_size:
        obj["Body"].close()
        raise Problem("service_unavailable")
    return ObjectResponse(obj, media_type, disposition)
