from datetime import UTC, datetime
from hashlib import sha256
from hmac import digest as hmac_digest
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from xml.etree import ElementTree

LOCAL_HTTP = build_opener(ProxyHandler({}))
S3_XML = "{http://s3.amazonaws.com/doc/2006-03-01/}"
EMPTY_SHA256 = sha256(b"").hexdigest()


class S3Error(ValueError):
    pass


class S3:
    def __init__(self, endpoint, region, bucket, access_key, secret_key):
        parsed = urlsplit(endpoint)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.path not in ("", "/") or (
            parsed.username or parsed.password or parsed.query or parsed.fragment
        ):
            raise S3Error("expected an HTTP(S) S3 endpoint without a path or credentials")
        self.endpoint = endpoint.rstrip("/")
        self.host = parsed.netloc
        self.region = region
        self.bucket = bucket
        self.access_key = access_key
        self.secret_key = secret_key

    def request(self, method, path, *, query=None, source=None, size=0, sha=EMPTY_SHA256, media_type=None, timeout=30):
        now = datetime.now(UTC)
        date, timestamp = now.strftime("%Y%m%d"), now.strftime("%Y%m%dT%H%M%SZ")
        scope = f"{date}/{self.region}/s3/aws4_request"
        path = quote(path, safe="/")
        parameters = urlencode(sorted((query or {}).items()), quote_via=quote)
        headers = {"host": self.host, "x-amz-content-sha256": sha, "x-amz-date": timestamp}
        if media_type:
            headers["content-type"] = media_type
        if method == "PUT":
            headers["content-length"] = str(size)
        signed = ";".join(sorted(headers))
        canonical_headers = "".join(f"{key}:{headers[key]}\n" for key in sorted(headers))
        canonical = "\n".join((method, path, parameters, canonical_headers, signed, sha))
        message = "\n".join(("AWS4-HMAC-SHA256", timestamp, scope, sha256(canonical.encode()).hexdigest()))
        key = f"AWS4{self.secret_key}".encode()
        for component in (date, self.region, "s3", "aws4_request"):
            key = hmac_digest(key, component.encode(), "sha256")
        signature = hmac_digest(key, message.encode(), "sha256").hex()
        headers["Authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
            f"SignedHeaders={signed}, Signature={signature}"
        )
        url = self.endpoint + path + (f"?{parameters}" if parameters else "")
        data = (source if source is not None else b"") if method == "PUT" else None
        return LOCAL_HTTP.open(Request(url, method=method, headers=headers, data=data), timeout=timeout)

    def status(self, method, path, *, timeout=2):
        try:
            with self.request(method, path, timeout=timeout) as response:
                return response.status
        except HTTPError as error:
            error.close()
            return error.code
        except (OSError, HTTPException):
            # Not ready: refused, reset or closed while the server starts (URLError is an OSError).
            return None

    def put(self, item, path):
        try:
            with path.open("rb") as source, self.request(
                "PUT", f"/{self.bucket}/{item['key']}", source=source, size=item["sizeBytes"],
                sha=item["sha256"], media_type=item["mediaType"],
            ):
                pass
        except (URLError, TimeoutError) as error:
            raise S3Error(f"{item['key']}: S3 PUT failed ({error})") from error

    def verify(self, item):
        digest = sha256()
        size = 0
        try:
            with self.request("GET", f"/{self.bucket}/{item['key']}") as response:
                media_type = response.headers.get_content_type()
                for block in iter(lambda: response.read(64 * 1024), b""):
                    size += len(block)
                    digest.update(block)
        except (URLError, TimeoutError) as error:
            raise S3Error(f"{item['key']}: S3 GET failed ({error})") from error
        if (size, digest.hexdigest(), media_type) != (item["sizeBytes"], item["sha256"], item["mediaType"]):
            raise S3Error(f"{item['key']}: object size, SHA-256 or media type differs from the manifest")

    def list_keys(self):
        query = {"list-type": "2"}
        while True:
            try:
                with self.request("GET", f"/{self.bucket}", query=query) as response:
                    result = ElementTree.parse(response).getroot()
            except (URLError, TimeoutError, ElementTree.ParseError) as error:
                raise S3Error(f"S3 ListObjectsV2 failed ({error})") from error
            for item in result.findall(f"{S3_XML}Contents"):
                yield item.findtext(f"{S3_XML}Key")
            if result.findtext(f"{S3_XML}IsTruncated") != "true":
                break
            token = result.findtext(f"{S3_XML}NextContinuationToken")
            if not token or token == query.get("continuation-token"):
                raise S3Error("missing or repeated S3 continuation token")
            query["continuation-token"] = token
