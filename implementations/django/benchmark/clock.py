import os
from datetime import UTC, datetime

from django.utils.timezone import now


def observation_time():
    """Business observation time for time-dependent reads such as overdue work."""
    if reference := os.environ.get("WB_BUSINESS_NOW"):
        return datetime.fromisoformat(reference).astimezone(UTC)
    return now()


def instant(value):
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
