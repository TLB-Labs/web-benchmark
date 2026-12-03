from contextvars import ContextVar
import json
import logging
import re


request_id = ContextVar("request_id", default=None)
REQUEST_ID = re.compile(rb"[0-9a-f]{32}")


class OperationalFormatter(logging.Formatter):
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


LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"operational": {"()": OperationalFormatter}},
    "handlers": {
        "stdout": {"class": "logging.StreamHandler", "stream": "ext://sys.stdout", "formatter": "operational"},
    },
    "loggers": {
        "uvicorn": {"handlers": [], "level": "INFO", "propagate": True},
    },
    "root": {"handlers": ["stdout"], "level": "INFO"},
}


class RequestContext:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        identifier = next((value for key, value in scope["headers"]
                           if key == b"x-request-id" and REQUEST_ID.fullmatch(value)), None)
        token = request_id.set(identifier.decode("ascii") if identifier is not None else None)
        try:
            await self.app(scope, receive, send)
        finally:
            request_id.reset(token)
