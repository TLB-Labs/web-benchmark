import re

from .logging import request_id


class RequestContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        identifier = request.headers.get("X-Request-Id", "")
        context = request_id.set(identifier if re.fullmatch(r"[0-9a-f]{32}", identifier) else None)
        try:
            request.get_host()
            return self.get_response(request)
        finally:
            request_id.reset(context)
