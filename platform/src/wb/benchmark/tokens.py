"""Private block bearer values and canonical database setup."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
import re
import secrets
import stat

from wb.benchmark.plan_io import encode

TOKEN = re.compile(r"[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]")
ID = re.compile(r"[1-9][0-9]{0,18}")
LIFETIME = timedelta(hours=24)


def write_block(path, users):
    issued = datetime.now(UTC).replace(microsecond=0)
    data = {
        "issuedAt": issued.isoformat(),
        "bearers": {key: secrets.token_urlsafe(32) for key in sorted(set(users), key=int)},
    }
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as target:
        target.write(encode(data))


def read_block(path, *, required=(), minimum=0):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "r") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise ValueError("block bearer file must be private and owned by the current user")
        data = json.load(source)
    issued = datetime.fromisoformat(data["issuedAt"])
    now = datetime.now(UTC)
    if issued.tzinfo is None or issued > now or issued + LIFETIME <= now + timedelta(seconds=minimum):
        raise ValueError("block bearer file has insufficient remaining lifetime")
    for key, value in data["bearers"].items():
        if not ID.fullmatch(key) or int(key) >= 2**63 or not TOKEN.fullmatch(value):
            raise ValueError("block bearer file contains an invalid user ID or bearer")
    if not set(required).issubset(data["bearers"]):
        raise ValueError("block bearer file is missing one or more planned users")
    return issued, data["bearers"]


def install_block(db, path):
    issued, bearers = read_block(path)
    rows = [
        f"({user}, '{sha256(bearer.encode('ascii')).hexdigest()}')"
        for user, bearer in bearers.items()
    ]
    if not rows:
        raise ValueError("block contains no users")
    values = ",\n".join(rows)
    stamp = issued.isoformat()
    try:
        db.execute(f"""
            CREATE TEMP TABLE wb_block_tokens (user_id bigint, digest text) ON COMMIT DROP;
            INSERT INTO wb_block_tokens VALUES {values};
            INSERT INTO public.tokens (user_id, digest, issued_at, expires_at, created_at, updated_at)
            SELECT user_id, digest, '{stamp}'::timestamptz, '{stamp}'::timestamptz + interval '24 hours',
                '{stamp}'::timestamptz, '{stamp}'::timestamptz FROM wb_block_tokens
            ON CONFLICT (digest) DO NOTHING;
            DO $wb$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM wb_block_tokens b
                    LEFT JOIN public.tokens t USING (digest)
                    WHERE t.user_id IS DISTINCT FROM b.user_id
                       OR t.issued_at IS DISTINCT FROM '{stamp}'::timestamptz
                       OR t.expires_at IS DISTINCT FROM '{stamp}'::timestamptz + interval '24 hours'
                ) THEN RAISE EXCEPTION 'block token collision'; END IF;
            END
            $wb$;
        """)
    except ValueError:
        raise ValueError("could not install canonical token rows for the block") from None
    return len(rows)
