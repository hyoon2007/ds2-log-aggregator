"""TLS intake gate with the selected drain strategy."""

from collections import Counter
from http.client import HTTPException, HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
import base64
import gzip
import hmac
import io
import socket
import ssl
import time
import zlib

from archive import digest
from stream import InvalidBody, RequestReader, body_blocks, content_length, forward

MAX_BODY = 8 * 1024 * 1024
MAX_EXPANDED = 32 * 1024 * 1024
MAX_RECORDS = 50000
CHECKPOINT_INTAKE_BACKLOG = 128


class Gate:
    def __init__(self, sealed=False, *, max_inflight=4, freshness=8):
        self.lock = Lock()
        self.sealed = sealed
        self.last_normal = None
        self.inflight = 0
        self.max_inflight = max_inflight
        self.freshness = freshness
        self.drain_issue = None

    def healthy(self):
        with self.lock:
            self.last_normal = time.monotonic()

    def unavailable(self):
        with self.lock:
            self.last_normal = None

    def seal(self):
        with self.lock:
            self.sealed = True

    def available(self):
        return (not self.sealed and self.last_normal is not None and
                time.monotonic() - self.last_normal <= self.freshness)

    def enter(self):
        with self.lock:
            if not self.available() or (self.max_inflight is not None and self.inflight >= self.max_inflight):
                return False
            self.inflight += 1
            return True

    def leave(self):
        with self.lock:
            self.inflight -= 1

    def drained(self):
        with self.lock:
            return self.sealed and self.inflight == 0

    def status(self):
        with self.lock:
            return self.available(), self.sealed, self.inflight

    def set_drain_issue(self, issue):
        with self.lock:
            self.drain_issue = issue

    def drain_metrics(self):
        with self.lock:
            reason = self.drain_issue
        if reason:
            return f'ds2_collector_scale_down_blocked{{reason="{reason}"}} 1\n'
        return 'ds2_collector_scale_down_blocked{reason="none"} 0\n'


class IntakeMetrics:
    def __init__(self):
        self.lock = Lock()
        self.posts = 0
        self.responses = Counter()
        self.compressed_bytes = 0

    def response(self, code):
        with self.lock:
            self.posts += 1
            self.responses[code] += 1

    def gzip_body(self, size):
        with self.lock:
            self.compressed_bytes += size

    def render(self):
        with self.lock:
            lines = [f"ds2_intake_posts_total {self.posts}",
                     f"ds2_intake_compressed_bytes_total {self.compressed_bytes}"]
            lines.extend(f'ds2_intake_responses_total{{code="{code}"}} {count}'
                         for code, count in sorted(self.responses.items()))
        return "\n".join(lines) + "\n"


def validated_body(body, encoding):
    if encoding == "gzip":
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as contents:
            body = contents.read(MAX_EXPANDED + 1)
        if len(body) > MAX_EXPANDED:
            raise ValueError("inflated body is too large")
    if not body:
        return None
    if body.endswith(b"\n"):
        body = body[:-1]
    if body.count(b"\n") >= MAX_RECORDS:
        raise ValueError("too many records")
    return body


def record_counts(body, encoding):
    return count_records(validated_body(body, encoding))


def count_records(body):
    # Vector's character-delimited framer removes only LF. Preserve CR, blank
    # frames and arbitrary bytes, including the final frame without a newline.
    return Counter(digest(line) for line in body.split(b"\n")) if body is not None else Counter()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def reply(self, code, body=b"", *, close=False, content_type="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if close:
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)


class Intake(Handler):
    def setup(self):
        super().setup()
        self.connection.settimeout(12)
        if getattr(self.server, "journal", None) is None:
            self.rfile.close()
            self.reader = RequestReader(self.connection)
            self.rfile = io.BufferedReader(self.reader)

    def exact(self, size):
        result = self.rfile.read(size)
        if len(result) != size:
            raise ValueError("request ended early")
        return result

    def authorized(self):
        return hmac.compare_digest(self.headers.get("Authorization", "").encode("latin1"), self.server.auth)

    def reply(self, code, *args, **kwargs):
        if self.command == "POST" and self.path == self.server.path and self.authorized():
            self.server.intake_metrics.response(code)
        return super().reply(code, *args, **kwargs)

    def body(self):
        length = self.headers.get_all("Content-Length", [])
        framing = self.headers.get_all("Transfer-Encoding", [])
        if not framing:
            if len(length) > 1:
                raise ValueError("ambiguous body length")
            size = int(length[0]) if length else 0
            if not 0 <= size <= MAX_BODY:
                raise ValueError("invalid body length")
            return self.exact(size)
        if length or len(framing) != 1 or framing[0].lower() != "chunked":
            raise ValueError("unsupported request framing")
        data = bytearray()
        while True:
            size = int(self.rfile.readline(8192).split(b";", 1)[0].strip(), 16)
            if not 0 <= size <= MAX_BODY - len(data):
                raise ValueError("invalid chunk size")
            if not size:
                for _ in range(32):
                    if self.rfile.readline(8192) == b"\r\n":
                        return bytes(data)
                raise ValueError("invalid request trailers")
            data.extend(self.exact(size))
            if self.exact(2) != b"\r\n":
                raise ValueError("invalid chunk terminator")

    def handle_expect_100(self):
        if not self.server.gate.status()[0]:
            self.reply(503, close=True)
            return False
        return super().handle_expect_100()

    def upstream_headers(self, encoding):
        return {
            "Authorization": self.server.auth.decode("latin1"),
            "Content-Encoding": encoding,
            "Content-Type": self.headers.get("Content-Type", "application/octet-stream"),
        }

    def forward_stream(self, encoding):
        received = 0
        body_complete = False

        def counted_blocks(length):
            nonlocal received, body_complete
            for block in body_blocks(self.rfile, length):
                received += len(block)
                yield block
            body_complete = True

        try:
            length = content_length(self.headers)
            code, close = forward(
                self.connection, self.reader, counted_blocks(length), length=length,
                headers=self.upstream_headers(encoding), path=self.path,
                port=self.server.vector_port, timeout=self.server.upstream_timeout,
            )
        except InvalidBody:
            code, close = 400, True
        except (OSError, HTTPException):
            code, close = 503, True
        finally:
            if encoding == "gzip" and body_complete:
                self.server.intake_metrics.gzip_body(received)
        self.reply(code, close=close or code >= 500)

    def do_POST(self):
        if self.path != self.server.path:
            self.reply(404, close=True)
            return
        if not self.authorized():
            self.reply(401, close=True)
            return
        if not self.server.gate.enter():
            self.reply(503, close=True)
            return
        try:
            encoding = self.headers.get("Content-Encoding", "identity").lower()
            if encoding not in ("gzip", "identity"):
                self.reply(415, close=True)
                return
            if self.server.journal is None:
                self.forward_stream(encoding)
                return
            try:
                payload = self.body()
                if encoding == "gzip":
                    self.server.intake_metrics.gzip_body(len(payload))
                expanded = validated_body(payload, encoding)
            except (ValueError, OSError, EOFError, zlib.error):
                self.reply(400, close=True)
                return
            upstream = HTTPConnection("127.0.0.1", self.server.vector_port, timeout=self.server.upstream_timeout)
            try:
                upstream.connect()
                self.server.journal.record(count_records(expanded))
                upstream.request("POST", self.path, payload, headers=self.upstream_headers(encoding))
                response = upstream.getresponse()
                response.read()
                code = response.status
            except (OSError, HTTPException):
                code = 503
            except Exception as error:
                self.server.logger.error("forwarding_stopped reason=%s", type(error).__name__)
                code = 503
            finally:
                upstream.close()
            self.reply(code, close=code >= 500)
        finally:
            self.server.gate.leave()


class Status(Handler):
    def do_GET(self):
        available, sealed, inflight = self.server.gate.status()
        if self.path == "/ready" or (self.path == "/ready-http" and self.server.intake_protocol == "http"):
            if available:
                try:
                    with socket.create_connection(("127.0.0.1", self.server.vector_port), timeout=.4):
                        self.reply(200)
                        return
                except OSError:
                    pass
            self.reply(503)
        elif self.path == "/metrics":
            body = (f"ds2_collector_accepting {int(available)}\n"
                    f"ds2_collector_draining {int(sealed)}\n"
                    f"ds2_collector_in_flight {inflight}\n"
                    f"{self.server.gate.drain_metrics()}"
                    f"{self.server.intake_metrics.render()}").encode()
            self.reply(200, body, content_type="text/plain; version=0.0.4")
        else:
            self.reply(404)


class IntakeReceiver(ThreadingHTTPServer):
    def __init__(self, address, *, backlog=None):
        if backlog is not None:
            if not 1 <= backlog <= 2147483647:
                raise ValueError("intake backlog must be between 1 and 2147483647")
            self.request_queue_size = backlog
        super().__init__(address, Intake)


class TLSReceiver(IntakeReceiver):
    def __init__(self, address, cert, key, logger, *, backlog=None):
        self.logger = logger
        self.certificate_files = (Path(cert), Path(key))
        self.loaded = None
        self.reload_certificate()
        super().__init__(address, backlog=backlog)

    def reload_certificate(self):
        # Kubernetes replaces the Secret projection symlink on rotation. Resolve
        # the files before reading them and swap contexts only after both load.
        files = tuple(path.resolve(strict=True) for path in self.certificate_files)
        if files != self.loaded:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(*files)
            self.context = context
            self.loaded = files

    def get_request(self):
        connection, address = super().get_request()
        try:
            try:
                self.reload_certificate()
            except OSError as error:
                self.logger.warning("Keeping the active TLS certificate after a reload error: %s", error)
            return self.context.wrap_socket(connection, server_side=True, do_handshake_on_connect=False), address
        except BaseException:
            connection.close()
            raise


def serve(gate, journal, logger, *, path, username, password, cert, key, vector_port,
          intake=("0.0.0.0", 8443), status=("0.0.0.0", 9690), upstream_timeout=10, intake_backlog=None,
          intake_protocol="https"):
    if intake_backlog is None and journal is None:
        intake_backlog = CHECKPOINT_INTAKE_BACKLOG
    if intake_protocol == "https":
        receiver = TLSReceiver(intake, cert, key, logger, backlog=intake_backlog)
    elif intake_protocol == "http" and journal is None:
        receiver = IntakeReceiver(intake, backlog=intake_backlog)
    else:
        raise ValueError("intake protocol must be https, or http in checkpoint mode")
    try:
        observer = ThreadingHTTPServer(status, Status)
    except OSError:
        receiver.server_close()
        raise
    observer.intake_protocol = intake_protocol
    intake_metrics = IntakeMetrics()
    for server in (receiver, observer):
        server.gate, server.vector_port, server.logger = gate, vector_port, logger
        server.intake_metrics = intake_metrics
    receiver.journal, receiver.path = journal, path
    receiver.upstream_timeout = upstream_timeout
    receiver.auth = b"Basic " + base64.b64encode(username + b":" + password)
    for server in (receiver, observer):
        Thread(target=server.serve_forever, daemon=True).start()
    return receiver, observer
