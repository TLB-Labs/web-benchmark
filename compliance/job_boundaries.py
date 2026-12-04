"""Loopback dependency observers. Forward traffic without recording wire contents."""

from contextlib import contextmanager, suppress
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import socket
from socketserver import StreamRequestHandler, ThreadingTCPServer
from struct import unpack
from threading import Event, Thread
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from wb.runtime.host import HOST
from wb.runtime.services import POSTGRES_PORT, S3_ENDPOINT

from compliance.fault_diagnostics import fault_step
from compliance.http import require


class HeldResponse:
    def __init__(self):
        self.arrived = Event()
        self.release = Event()
        self.observed_at = None
        self.target = None
        self.replayed = Event()
        self.replayed_at = None
        self.replayed_target = None
        self.handler_failed = Event()
        self.upstream_failed = Event()

    def hold(self):
        self.observed_at = monotonic()
        self.arrived.set()
        self.release.wait(190)

    def wait(self, seconds=5):
        if not self.arrived.wait(seconds):
            require(not self.handler_failed.is_set(), "The dependency observer could not forward its protocol")
            require(not self.upstream_failed.is_set(), "The S3 observer could not relay the upstream exchange")
            require(False, "The dependency did not return success at the held boundary")
        return self.observed_at


class Proxy(ThreadingTCPServer):
    daemon_threads = True

    def handle_error(self, request, address):
        self.hold.handler_failed.set()


@contextmanager
def serve(handler, hold):
    with fault_step("Dependency observer"), Proxy((HOST, 0), handler) as server:
        server.hold = hold
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        try:
            yield server.server_address[1]
            require(not hold.handler_failed.is_set(), "The dependency observer could not forward its protocol")
        finally:
            hold.release.set()
            server.shutdown()
            thread.join()


def forward(client, server):
    try:
        while data := client.recv(65536):
            server.sendall(data)
    except OSError:
        pass
    finally:
        with suppress(OSError):
            server.shutdown(socket.SHUT_RDWR)


class PostgreSQLCommitHandler(StreamRequestHandler):
    # No buffered client reads: after the startup packet, forward uses recv().
    rbufsize = 0

    def handle(self):
        try:
            with socket.create_connection((HOST, POSTGRES_PORT)) as upstream, upstream.makefile("rb") as replies:
                while size := read_exact(self.rfile, 4):
                    length, = unpack("!I", size)
                    message = read_exact(self.rfile, length - 4)
                    upstream.sendall(size + message)
                    if message not in (b"\x04\xd2\x16\x2f", b"\x04\xd2\x16\x30"):
                        break
                    # The pinned PostgreSQL configuration replies N for SSL/GSS.
                    flag = replies.read(1)
                    self.request.sendall(flag)
                    require(flag == b"N", "PostgreSQL commit observation requires the loopback plaintext transport")
                else:
                    return

                worker = Thread(target=forward, args=(self.request, upstream), daemon=True)
                worker.start()
                backend = None
                hold = self.server.hold
                while kind := replies.read(1):
                    size = read_exact(replies, 4)
                    length, = unpack("!I", size)
                    message = read_exact(replies, length - 4)
                    if kind == b"K":
                        backend, = unpack("!I", message[:4])
                    if (
                        kind == b"C" and message == b"COMMIT\x00"
                        and hold.target is not None and backend == hold.target and not hold.arrived.is_set()
                    ):
                        hold.hold()
                    self.request.sendall(kind + size + message)
        except OSError:
            # The fault controller deliberately disconnects clients mid-response.
            pass
        finally:
            with suppress(OSError):
                self.request.shutdown(socket.SHUT_RDWR)


def read_exact(stream, count):
    data = bytearray()
    while len(data) < count:
        chunk = stream.read(count - len(data))
        if not chunk:
            if data:
                raise OSError("incomplete dependency message")
            break
        data.extend(chunk)
    return bytes(data)


@contextmanager
def postgres_commit_boundary():
    hold = HeldResponse()
    with serve(PostgreSQLCommitHandler, hold) as port:
        yield port, hold


class S3Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def relay(self):
        upstream = urlsplit(S3_ENDPOINT)
        connection = HTTPConnection(upstream.hostname, upstream.port, timeout=5)
        response_read = False
        try:
            connection.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
            for name, value in self.headers.items():
                connection.putheader(name, value)
            connection.endheaders()
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                self.relay_chunks(connection)
            else:
                self.relay_bytes(connection, int(self.headers.get("Content-Length", 0)))

            reply = connection.getresponse()
            content = reply.read()
            response_read = True
            self.observe(reply.status, self.server.hold)
            self.send_response_only(reply.status)
            for name, value in reply.getheaders():
                if name.lower() not in {"transfer-encoding", "connection", "content-length"}:
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(content)
        except OSError:
            if not response_read:
                self.server.hold.upstream_failed.set()
        finally:
            connection.close()
            self.close_connection = True

    def relay_bytes(self, connection, count):
        while count:
            data = read_exact(self.rfile, min(count, 65536))
            if not data:
                raise OSError("incomplete S3 body")
            connection.send(data)
            count -= len(data)

    def relay_chunks(self, connection):
        # Preserve AWS chunk signatures and trailers verbatim on the wire.
        while line := self.rfile.readline():
            connection.send(line)
            size = int(line.split(b";", 1)[0], 16)
            if size == 0:
                while trailer := self.rfile.readline():
                    connection.send(trailer)
                    if trailer == b"\r\n":
                        return
                break
            self.relay_bytes(connection, size + 2)
        raise OSError("incomplete chunked S3 body")


class S3DeleteHandler(S3Handler):
    do_DELETE = S3Handler.relay
    do_HEAD = S3Handler.relay

    def observe(self, status, hold):
        # Match the object path independently of SDK operation query parameters.
        if urlsplit(self.path).path == hold.target:
            deleted = self.command == "DELETE" and 200 <= status < 300
            if deleted and not hold.arrived.is_set():
                hold.hold()
            elif hold.release.is_set() and (deleted or status == 404):
                hold.replayed_at = monotonic()
                hold.replayed.set()


class S3WriteHandler(S3Handler):
    do_PUT = S3Handler.relay
    do_POST = S3Handler.relay
    do_HEAD = S3Handler.relay
    do_GET = S3Handler.relay
    do_DELETE = S3Handler.relay

    def observe(self, status, hold):
        target = urlsplit(self.path)
        query = parse_qs(target.query, keep_blank_values=True)
        stored = ((self.command == "PUT" and "partNumber" not in query)
                  or (self.command == "POST" and "uploadId" in query))
        if stored and 200 <= status < 300:
            if not hold.arrived.is_set():
                hold.target = target.path
                hold.hold()
            else:
                hold.replayed_target = target.path
                hold.replayed_at = monotonic()
                hold.replayed.set()
                hold.release.wait(190)


@contextmanager
def s3_delete_boundary(path):
    hold = HeldResponse()
    hold.target = path
    with serve(S3DeleteHandler, hold) as port:
        yield port, hold


@contextmanager
def s3_write_boundary():
    hold = HeldResponse()
    with serve(S3WriteHandler, hold) as port:
        yield port, hold
