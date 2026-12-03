import json
import logging
from contextvars import ContextVar


request_id = ContextVar("request_id", default=None)


class OperationalFormatter(logging.Formatter):
    """Emit safe operational metadata even for exceptions from dependencies."""

    def format(self, record):
        payload = {
            "time": self.formatTime(record),
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": getattr(record, "event", record.funcName),
        }
        if identifier := request_id.get():
            payload["requestId"] = identifier
        if error_type := getattr(record, "error_type", None):
            payload["errorType"] = error_type
        if record.exc_info:
            payload["errorType"] = record.exc_info[0].__name__
        return json.dumps(payload, separators=(",", ":"))
