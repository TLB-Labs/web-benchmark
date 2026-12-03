"""Disposable HTTP and FastCGI processes for the platform runtime tests."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import socketserver
import struct
import sys
import time
from urllib.parse import urlsplit


def response(path, length, request_id):
    match urlsplit(path).path:
        case "/_bench/live" | "/_bench/ready":
            return "204 No Content", b""
        case "/upload":
            return "200 OK", str(length).encode()
        case "/app-too-large":
            return "413 Content Too Large", b'{"from":"entry"}'
        case "/slow":
            time.sleep(6)
            return "200 OK", b""
        case _:
            return "200 OK", request_id.encode()


class Http(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        length = len(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        status, body = response(self.path, length, self.headers.get("X-Request-Id", ""))
        self.send_response(int(status.split()[0]))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *args):
        pass


def parameter_length(source, offset):
    if source[offset] & 0x80:
        return int.from_bytes(source[offset:offset + 4], "big") & 0x7fffffff, offset + 4
    return source[offset], offset + 1


def decode_params(source):
    params = {}
    offset = 0
    while offset < len(source):
        name_len, offset = parameter_length(source, offset)
        value_len, offset = parameter_length(source, offset)
        boundary = offset + name_len
        params[source[offset:boundary].decode()] = source[boundary:boundary + value_len].decode()
        offset = boundary + value_len
    return params


class FastCGI(socketserver.StreamRequestHandler):
    def handle(self):
        params = bytearray()
        body_bytes = 0
        while header := self.rfile.read(8):
            _, kind, request_id, length, padding, _ = struct.unpack("!BBHHBB", header)
            data = self.rfile.read(length)
            self.rfile.read(padding)
            if kind == 4:
                params.extend(data)
            if kind == 5:
                body_bytes += length
                if length == 0:
                    break
        else:
            return
        environment = decode_params(params)
        assert environment["SCRIPT_FILENAME"] == "/app/public/index.php"
        status, body = response(environment["REQUEST_URI"], body_bytes, environment["HTTP_X_REQUEST_ID"])
        payload = f"Status: {status}\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
        for kind, data in [(6, payload), (6, b""), (3, bytes(8))]:
            self.wfile.write(struct.pack("!BBHHBB", 1, kind, request_id, len(data), 0, 0) + data)


class FastCGIServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


def worker():
    path = Path(os.environ["WB_WORKER_READY_FILE"])
    path.with_suffix(".tmp").touch()
    path.with_suffix(".tmp").replace(path)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    while True:
        signal.pause()


match sys.argv[1]:
    case "http":
        ThreadingHTTPServer((os.environ["WB_LISTEN_HOST"], int(os.environ["WB_LISTEN_PORT"])), Http).serve_forever()
    case "fastcgi":
        FastCGIServer(
            (os.environ["WB_LISTEN_HOST"], int(os.environ["WB_LISTEN_PORT"])), FastCGI
        ).serve_forever()
    case "worker":
        worker()
    case "bookkeeping":
        assert "wb_admin:" in os.environ["WB_DATABASE_URL"]
    case "inspect":
        assert "wb_entry:" in os.environ["WB_DATABASE_URL"]
        print(json.dumps({"jobs": {"queued": 0, "running": 0, "scheduled_retries": 0, "terminal_failures": 0}}))
