"""Forward an HTTP request body with bounded buffering and early response handling."""

from contextlib import closing
from http.client import HTTPConnection, HTTPException
import io
from math import ceil
import select
import ssl
from time import monotonic


BLOCK_BYTES = 64 * 1024


class InvalidBody(ValueError):
    pass


class EarlyResponse(Exception):
    pass


class RequestReader(io.RawIOBase):
    def __init__(self, connection):
        self.receive = connection.recv_into

    def readable(self):
        return True

    def readinto(self, buffer):
        return self.receive(buffer)


def content_length(headers):
    lengths = headers.get_all("Content-Length", [])
    encodings = headers.get_all("Transfer-Encoding", [])
    if encodings:
        if lengths or len(encodings) != 1 or encodings[0].strip().lower() != "chunked":
            raise InvalidBody("unsupported request framing")
        return None
    if not lengths:
        return 0
    value = lengths[0].strip()
    if len(lengths) != 1 or not value.isascii() or not value.isdecimal():
        raise InvalidBody("invalid content length")
    try:
        return int(value)
    except ValueError as error:
        raise InvalidBody("invalid content length") from error


def body_blocks(body, length):
    def blocks(remaining):
        while remaining:
            block = body.read1(min(remaining, BLOCK_BYTES))
            if not block:
                raise InvalidBody("request ended early")
            remaining -= len(block)
            yield block

    if length is not None:
        yield from blocks(length)
        return

    while True:
        line = body.readline(8192)
        size = line[:-2].split(b";", 1)[0] if line.endswith(b"\r\n") else b""
        if not size or any(byte not in b"0123456789abcdefABCDEF" for byte in size):
            raise InvalidBody("invalid chunk size")
        chunk_length = int(size, 16)
        if not chunk_length:
            for _ in range(32):
                trailer = body.readline(8192)
                if trailer == b"\r\n":
                    return
                if not trailer.endswith(b"\r\n"):
                    break
            raise InvalidBody("invalid request trailers")
        yield from blocks(chunk_length)
        if body.read(2) != b"\r\n":
            raise InvalidBody("invalid chunk terminator")


class Relay:
    def __init__(self, client, upstream, timeout):
        self.client = client
        self.upstream = upstream
        self.client_timeout = client.gettimeout()
        self.timeout = timeout

    def wait(self, connection, event, deadline, *, pending=False):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("request body transfer timed out")
        watcher = select.poll()
        watcher.register(self.upstream, select.POLLIN)
        if not pending:
            watcher.register(connection, event | (select.POLLIN if connection is self.upstream else 0))
        ready = dict(watcher.poll(0 if pending else ceil(remaining * 1000)))
        upstream_events = ready.get(self.upstream.fileno(), 0)
        if upstream_events & (select.POLLIN | select.POLLHUP | select.POLLERR):
            raise EarlyResponse
        if not pending and not ready:
            raise TimeoutError("request body transfer timed out")

    def receive(self, buffer):
        deadline = monotonic() + self.client_timeout
        direction = select.POLLIN
        try:
            while True:
                pending = (direction == select.POLLIN and isinstance(self.client, ssl.SSLSocket)
                           and self.client.pending() > 0)
                self.wait(self.client, direction, deadline, pending=pending)
                try:
                    return self.client.recv_into(buffer)
                except ssl.SSLWantWriteError:
                    direction = select.POLLOUT
                except (ssl.SSLWantReadError, BlockingIOError):
                    direction = select.POLLIN
        except OSError as error:
            raise InvalidBody("request body was not received") from error

    def send(self, data):
        remaining = memoryview(data)
        deadline = monotonic() + self.timeout
        while remaining:
            self.wait(self.upstream, select.POLLOUT, deadline)
            try:
                sent = self.upstream.send(remaining)
            except BlockingIOError:
                continue
            except OSError as error:
                # A rejection can arrive between poll() and send().
                check = select.poll()
                check.register(self.upstream, select.POLLIN)
                if check.poll(0):
                    raise EarlyResponse from error
                raise
            if not sent:
                raise OSError("Vector connection closed during upload")
            remaining = remaining[sent:]
            deadline = monotonic() + self.timeout


def forward(client, reader, blocks, *, length, headers, path, port, timeout):
    with closing(HTTPConnection("127.0.0.1", port, timeout=timeout)) as upstream:
        upstream.putrequest("POST", path)
        for name, value in headers.items():
            upstream.putheader(name, value)
        if length is None:
            upstream.putheader("Transfer-Encoding", "chunked")
        else:
            upstream.putheader("Content-Length", str(length))
        upstream.endheaders()

        relay = Relay(client, upstream.sock, timeout)
        complete = False
        try:
            client.setblocking(False)
            upstream.sock.setblocking(False)
            reader.receive = relay.receive
            for block in blocks:
                if length is None:
                    relay.send(f"{len(block):x}\r\n".encode("ascii") + block + b"\r\n")
                else:
                    relay.send(block)
            if length is None:
                relay.send(b"0\r\n\r\n")
            complete = True
        except EarlyResponse:
            pass
        finally:
            reader.receive = client.recv_into
            client.settimeout(relay.client_timeout)
            upstream.sock.settimeout(timeout)

        with upstream.getresponse() as response:
            if not complete and response.status < 400:
                raise HTTPException("Vector replied before it received the complete body")
            return response.status, not complete
