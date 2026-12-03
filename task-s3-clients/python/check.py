import asyncio
import hashlib
import os
import sys
import tracemalloc
from pathlib import Path
from contextlib import closing

from botocore.config import Config
from botocore.exceptions import ClientError

BUCKET = os.environ["S3_BUCKET"]
ENDPOINT = os.environ["S3_ENDPOINT"]
INPUT = Path(os.environ["S3_FILE"])
EXPECTED = Path("/fixture/sha256").read_text().strip()
SIZE = INPUT.stat().st_size
CHUNK = 128 * 1024


def check_bytes(digest, count):
    actual = digest.hexdigest()
    assert (count, actual) == (SIZE, EXPECTED), (count, actual)
    print(f"PASS download bytes={count} sha256={actual}")


def verify(body):
    digest = hashlib.sha256()
    count = 0
    while chunk := body.read(CHUNK):
        digest.update(chunk)
        count += len(chunk)
    check_bytes(digest, count)


def config(mode):
    options = {}
    if mode in ("when_supported", "when_required"):
        options.update(request_checksum_calculation=mode, response_checksum_validation=mode)
    return Config(s3={"addressing_style": "path"}, retries={"total_max_attempts": 1}, **options)


def location(client, mode):
    key = f"{os.environ['S3_RUN']}/{client}/{mode}/attachment.bin"
    print(f"\n=== {client} mode={mode} key={key} ===", flush=True)
    return key


def attempt(action):
    try:
        action()
        return True
    except Exception as error:
        print(f"FAIL {type(error).__name__}: {error}")
        return False


def finish_delete(remove, head, key):
    remove(key)
    try:
        head(key)
    except ClientError as error:
        assert error.response["ResponseMetadata"]["HTTPStatusCode"] == 404, error
    else:
        raise AssertionError("object still exists")
    print("PASS delete and HEAD 404")
    remove(f"{key}-never-created")
    print("PASS delete missing key")


def boto(mode):
    import boto3

    key = location("boto3", mode)
    with closing(boto3.client("s3", endpoint_url=ENDPOINT, config=config(mode))) as client:
        options = {"Bucket": BUCKET, "Key": key}
        uploaded = False
        try:
            with INPUT.open("rb") as file:
                extra = {"ChecksumAlgorithm": "CRC64NVME"} if mode == "crc64" else {}
                result = client.put_object(Body=file, ContentLength=SIZE, **options, **extra)
            print(f"PASS upload file-backed PutObject HTTP {result['ResponseMetadata']['HTTPStatusCode']}")
            uploaded = True
        except ClientError as error:
            print(f"FAIL upload {error}")
        try:
            if uploaded:
                extra = {"ChecksumMode": "ENABLED"} if mode == "crc64" else {}
                with client.get_object(**options, **extra)["Body"] as body:
                    verify(body)
        finally:
            finish_delete(
                lambda name: client.delete_object(Bucket=BUCKET, Key=name),
                lambda name: client.head_object(Bucket=BUCKET, Key=name),
                key,
            )
        assert uploaded, "upload failed"


def measured(label, action, limit=None):
    tracemalloc.start()
    try:
        action()
    finally:
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        print(f"MEASURE {label} Python traced allocation peak={peak}")
    if limit is not None:
        assert peak < limit, f"{label} allocated at least the object size"


def django_storage(mode):
    from boto3.s3.transfer import TransferConfig
    from django.core.files import File
    from django.core.files.storage import storages

    key = location("django-storages", mode)
    options = {"bucket_name": BUCKET, "endpoint_url": ENDPOINT, "client_config": config(mode)}
    if mode != "default":
        options["max_memory_size"] = 1024 * 1024
        options["transfer_config"] = TransferConfig(multipart_threshold=16 * 1024 * 1024)
    store = storages.create_storage({"BACKEND": "storages.backends.s3.S3Storage", "OPTIONS": options})
    client = store.connection.meta.client

    def upload():
        with INPUT.open("rb") as source:
            assert store.save(key, File(source, name="attachment.bin")) == key
        print("PASS django-storages save round trip to S3")

    def download():
        if mode == "direct_download":
            body = client.get_object(Bucket=store.bucket_name, Key=key)["Body"]
            with body:
                verify(body)
            print("PASS direct stream from Django-configured boto3 client")
            return
        with store.open(key, "rb") as body:
            verify(body)
            rolled = body.file._rolled
            print(f"Django download rolled to disk={rolled}")
            assert rolled, "download held the complete object in RAM"

    uploaded = attempt(lambda: measured("Django upload", upload, limit=SIZE))
    downloaded = attempt(lambda: measured("Django download", download))
    store.delete(key)
    assert not store.exists(key), "object still exists"
    print("PASS delete and HEAD 404")
    store.delete(f"{key}-never-created")
    print("PASS delete missing key")
    assert downloaded, "Django transfer check failed"


async def async_boto(mode):
    from aiobotocore.session import get_session

    key = location("aiobotocore", mode)
    async with get_session().create_client("s3", endpoint_url=ENDPOINT, config=config(mode)) as client:
        options = {"Bucket": BUCKET, "Key": key}
        uploaded = False
        try:
            with INPUT.open("rb") as file:
                result = await client.put_object(Body=file, ContentLength=SIZE, **options)
            print(f"PASS upload file-backed PutObject HTTP {result['ResponseMetadata']['HTTPStatusCode']}")
            uploaded = True
        except ClientError as error:
            print(f"FAIL upload {error}")
        try:
            if uploaded:
                result = await client.get_object(**options)
                async with result["Body"] as body:
                    digest = hashlib.sha256()
                    count = 0
                    async for chunk in body.iter_chunks(CHUNK):
                        digest.update(chunk)
                        count += len(chunk)
                    check_bytes(digest, count)
        finally:
            await client.delete_object(**options)
            try:
                await client.head_object(**options)
            except ClientError as error:
                assert error.response["ResponseMetadata"]["HTTPStatusCode"] == 404, error
            else:
                raise AssertionError("object still exists")
            print("PASS delete and HEAD 404")
            await client.delete_object(Bucket=BUCKET, Key=f"{key}-never-created")
            print("PASS delete missing key")
        assert uploaded, "upload failed"


if sys.argv[1] == "sync":
    import django
    from django.conf import settings

    settings.configure(SECRET_KEY="disposable-fixture", INSTALLED_APPS=[])
    django.setup()
    cases = [(boto, mode) for mode in ("default", "when_supported", "when_required")]
    cases += [(django_storage, mode) for mode in ("default", "when_supported", "when_required", "direct_download")]
elif sys.argv[1] == "crt":
    cases = [(boto, "crc64")]
else:
    cases = [(lambda mode: asyncio.run(async_boto(mode)), mode)
             for mode in ("default", "when_supported", "when_required")]

results = [attempt(lambda: client(mode)) for client, mode in cases]
sys.exit(not all(results))
