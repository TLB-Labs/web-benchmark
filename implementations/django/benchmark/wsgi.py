import os
import re
from urllib.parse import unquote_to_bytes

from django.core.wsgi import get_wsgi_application


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "benchmark.settings")
django_application = get_wsgi_application()


def application(environ, start_response):
    raw_path = environ.get("RAW_URI", "").partition("?")[0]
    if re.search(r"%2f", raw_path, re.IGNORECASE):
        # Keep an encoded slash within its segment so DRF validates the
        # malformed ID after authenticating. Neither value is a valid ID.
        segments = [unquote_to_bytes(part).replace(b"/", b"%2F") for part in raw_path.split("/")]
        environ["PATH_INFO"] = b"/".join(segments).decode("latin-1")
    return django_application(environ, start_response)
