"""Create the bucket with SigV4 and write a reproducible fixture in bounded chunks."""
import hashlib
import hmac
import os
import random
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

region = os.environ["AWS_REGION"]
bucket = os.environ["S3_BUCKET"]
access = os.environ["AWS_ACCESS_KEY_ID"]
secret = os.environ["AWS_SECRET_ACCESS_KEY"]
host = "rustfs:9000"
empty_hash = hashlib.sha256(b"").hexdigest()


def create_bucket():
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    date = timestamp[:8]
    scope = f"{date}/{region}/s3/aws4_request"
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical = (
        f"PUT\n/{bucket}\n\nhost:{host}\nx-amz-content-sha256:{empty_hash}\n"
        f"x-amz-date:{timestamp}\n\n{signed_headers}\n{empty_hash}"
    )
    to_sign = f"AWS4-HMAC-SHA256\n{timestamp}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
    signing_key = f"AWS4{secret}".encode()
    for part in (date, region, "s3", "aws4_request"):
        signing_key = hmac.digest(signing_key, part.encode(), "sha256")
    signature = hmac.digest(signing_key, to_sign.encode(), "sha256").hex()
    request = urllib.request.Request(
        f"http://{host}/{bucket}", data=b"", method="PUT",
        headers={
            "x-amz-content-sha256": empty_hash,
            "x-amz-date": timestamp,
            "Authorization": (
                f"AWS4-HMAC-SHA256 Credential={access}/{scope}, "
                f"SignedHeaders={signed_headers}, Signature={signature}"
            ),
        },
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        print(f"create bucket HTTP {response.status}")


for attempt in range(30):
    try:
        create_bucket()
        break
    except urllib.error.HTTPError as error:
        if error.code < 500:
            raise RuntimeError(error.read().decode()) from error
    except (urllib.error.URLError, TimeoutError):
        pass
    time.sleep(1)
else:
    raise RuntimeError("RustFS did not accept CreateBucket")

digest = hashlib.sha256()
random_source = random.Random(27)
with open(os.environ["S3_FILE"], "wb") as fixture:
    for _ in range(100):
        chunk = random_source.randbytes(100_000)
        fixture.write(chunk)
        digest.update(chunk)
expected = digest.hexdigest()
Path("/fixture/sha256").write_text(expected + "\n")
print(f"fixture bytes=10000000 sha256={expected}")
