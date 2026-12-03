from datetime import UTC, datetime
from os import environ


def utc_now() -> datetime:
    return datetime.now(UTC)


def business_now() -> datetime:
    fixed = environ.get("WB_BUSINESS_NOW")
    return datetime.fromisoformat(fixed).astimezone(UTC) if fixed else utc_now()
