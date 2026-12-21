"""Checks for checkpoint-mode forwarding of a streaming request body."""

from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import gzip
import logging
import os
import ssl
import subprocess
import unittest

from gateway import Gate, TLSReceiver, serve


class VectorFixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def status(self, code):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if self.server.reject_on_headers:
            self.status(413)
            return
        if self.headers.get("Transfer-Encoding") == "chunked":
            data = bytearray()
            while length := int(self.rfile.readline().strip(), 16):
                data.extend(self.rfile.read(length))
                self.rfile.read(2)
                self.server.first_bytes.set()
                if self.server.reject_after_chunk:
                    self.status(413)
                    return
            self.rfile.readline()
            payload = bytes(data)
        else:
            size = int(self.headers["Content-Length"])
            start = self.rfile.read(min(16, size))
            self.server.first_bytes.set()
            payload = start + self.rfile.read(size - len(start))
        self.server.request = (self.headers["Content-Encoding"], payload)
        self.status(200)


class Streaming(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.cert, cls.key = (Path(work.name) / name for name in ("tls.crt", "tls.key"))
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                        "-keyout", str(cls.key),
                        "-out", str(cls.cert)], check=True, capture_output=True)
        cls.context = ssl.create_default_context(cafile=str(cls.cert))

    def setUp(self):
        self.vector = ThreadingHTTPServer(("127.0.0.1", 0), VectorFixture)
        self.vector.first_bytes = Event()
        self.vector.request = None
        self.vector.reject_on_headers = self.vector.reject_after_chunk = False
        Thread(target=self.vector.serve_forever, daemon=True).start()
        self.addCleanup(self.stop, self.vector)
        self.gate = Gate(max_inflight=None, freshness=30)
        self.gate.healthy()
        address = ("127.0.0.1", 0)
        self.receiver, self.observer = serve(
            self.gate, None, logging.getLogger(__name__), path="/ds2", username=b"test",
            password=b"test", cert=self.cert, key=self.key, vector_port=self.vector.server_port,
            intake=address, status=address, upstream_timeout=2,
        )
        self.addCleanup(self.stop, self.observer)
        self.addCleanup(self.stop, self.receiver)

    @staticmethod
    def stop(server):
        server.shutdown()
        server.server_close()

    def client(self):
        return HTTPSConnection("localhost", self.receiver.server_port, timeout=3, context=self.context)

    def headers(self, client, length):
        client.putrequest("POST", "/ds2")
        client.putheader("Authorization", "Basic dGVzdDp0ZXN0")
        client.putheader("Content-Encoding", "gzip")
        if length is None:
            client.putheader("Transfer-Encoding", "chunked")
        else:
            client.putheader("Content-Length", str(length))
        client.endheaders()

    def test_half_body_reaches_vector_before_the_request_is_complete(self):
        payload = gzip.compress(os.urandom(100_000))
        halfway = len(payload) // 2
        with closing(self.client()) as client:
            self.headers(client, len(payload))
            client.send(payload[:halfway])
            self.assertTrue(self.vector.first_bytes.wait(1.5))
            self.assertIsNone(self.vector.request)
            self.assertEqual(self.gate.status()[2], 1)
            self.gate.seal()
            self.assertFalse(self.gate.drained())
            with closing(self.client()) as new:
                self.headers(new, 0)
                self.assertEqual(new.getresponse().status, 503)
            client.send(payload[halfway:])
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            response.read()
        self.assertEqual(self.vector.request, ("gzip", payload))
        self.assertTrue(self.gate.drained())
        self.assertEqual(self.receiver.intake_metrics.compressed_bytes, len(payload))

    def test_forwards_large_record_count_in_chunked_gzip_and_keeps_connection(self):
        payload = gzip.compress(b"row\n" * 50_001)
        with closing(self.client()) as client:
            for _ in range(2):
                self.headers(client, None)
                for block in (payload[:9], payload[9:]):
                    client.send(f"{len(block):x}\r\n".encode() + block + b"\r\n")
                client.send(b"0\r\n\r\n")
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                response.read()
                self.assertEqual(self.vector.request, ("gzip", payload))

    def test_early_header_rejection_is_relayed_before_client_sends_body(self):
        self.vector.reject_on_headers = True
        with closing(self.client()) as client:
            self.headers(client, 10_000)
            response = client.getresponse()
            self.assertEqual(response.status, 413)
            self.assertEqual(response.getheader("Connection"), "close")

    def test_midstream_rejection_is_relayed_before_final_chunk(self):
        self.vector.reject_after_chunk = True
        with closing(self.client()) as client:
            self.headers(client, None)
            client.send(b"3\r\nabc\r\n")
            response = client.getresponse()
            self.assertEqual(response.status, 413)
            self.assertEqual(response.getheader("Connection"), "close")
        self.assertEqual(self.receiver.intake_metrics.compressed_bytes, 0)

    def test_disabled_admission_cap_still_tracks_requests(self):
        self.assertTrue(all(self.gate.enter() for _ in range(24)))
        self.gate.seal()
        self.assertFalse(self.gate.enter())
        self.assertFalse(self.gate.drained())
        for _ in range(24):
            self.gate.leave()
        self.assertTrue(self.gate.drained())

    def test_checkpoint_intake_uses_backlog_128_and_supports_a_smaller_override(self):
        self.assertEqual(self.receiver.request_queue_size, 128)
        self.assertEqual(self.observer.request_queue_size, ThreadingHTTPServer.request_queue_size)
        with TLSReceiver(("127.0.0.1", 0), self.cert, self.key, logging.getLogger(__name__), backlog=5) as receiver:
            self.assertEqual(receiver.request_queue_size, 5)

    def test_internal_http_intake_still_requires_authentication_and_obeys_the_drain_gate(self):
        address = ("127.0.0.1", 0)
        receiver, observer = serve(
            self.gate, None, logging.getLogger(__name__), path="/ds2", username=b"test",
            password=b"test", cert=None, key=None, vector_port=self.vector.server_port,
            intake=address, status=address, intake_protocol="http",
        )
        self.addCleanup(self.stop, receiver)
        self.addCleanup(self.stop, observer)
        self.assertEqual(receiver.request_queue_size, 128)
        with closing(HTTPConnection(*observer.server_address, timeout=3)) as health:
            health.request("GET", "/ready-http")
            self.assertEqual(health.getresponse().status, 200)
        with closing(HTTPConnection(*receiver.server_address, timeout=3)) as client:
            client.request("POST", "/ds2", body=b"")
            self.assertEqual(client.getresponse().status, 401)
        payload = gzip.compress(b"first\nsecond\n")
        headers = {"Authorization": "Basic dGVzdDp0ZXN0", "Content-Encoding": "gzip"}
        with closing(HTTPConnection(*receiver.server_address, timeout=3)) as client:
            client.request("POST", "/ds2", body=payload, headers=headers)
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            response.read()
            self.assertEqual(self.vector.request, ("gzip", payload))
            self.gate.seal()
            client.request("POST", "/ds2", body=payload, headers=headers)
            self.assertEqual(client.getresponse().status, 503)
