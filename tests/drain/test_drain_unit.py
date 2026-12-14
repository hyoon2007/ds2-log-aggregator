"""Focused checks for the persistent proof and the ingress gate."""

from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import gzip
import logging
import shutil
import socket
import ssl
import subprocess
import unittest

from archive import Journal, digest, initialize
from aggregate import Drain
from checkpoint import Store
from gateway import Gate, TLSReceiver, record_counts


class Stored:
    def __init__(self, *records):
        self.contents = Counter(digest(record) for record in records)

    def records(self, _):
        yield self.contents


class Safety(unittest.TestCase):
    @unittest.skipUnless(shutil.which("openssl"), "openssl is needed to generate test certificates")
    def test_tls_uses_the_rotated_secret_without_restarting_the_server(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for revision in ("first", "second"):
                version = root / revision
                version.mkdir()
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                                "-days", "1", "-subj", "/CN=localhost", "-keyout", version / "tls.key",
                                "-out", version / "tls.crt"], check=True, capture_output=True)
            (root / "current").symlink_to("first")
            logger = logging.getLogger(__name__)
            with TLSReceiver(("127.0.0.1", 0), root / "current/tls.crt", root / "current/tls.key", logger) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    client = ssl.create_default_context(cafile=str(root / "first/tls.crt"))
                    client.load_verify_locations(cafile=str(root / "second/tls.crt"))
                    for revision in ("first", "second"):
                        (root / "next").symlink_to(revision)
                        (root / "next").replace(root / "current")
                        with socket.create_connection(server.server_address, timeout=2) as connection:
                            with client.wrap_socket(connection, server_hostname="localhost") as tls:
                                expected = ssl.PEM_cert_to_DER_cert((root / revision / "tls.crt").read_text())
                                self.assertEqual(tls.getpeercert(binary_form=True), expected)
                                tls.sendall(b"GET / HTTP/1.0\r\n\r\n")
                                with tls.makefile("rb") as reply:
                                    self.assertTrue(reply.read().startswith(b"HTTP/1.1 501"))
                finally:
                    server.shutdown()
                    thread.join(timeout=2)

    def test_counts_exact_bytes_and_multiplicity(self):
        with TemporaryDirectory() as directory, closing(Journal(directory, "a")) as journal:
            body = gzip.compress(b"same\r\nsame\r\n\nlast")
            journal.record(record_counts(body, "gzip"))
            self.assertEqual(journal.count(), 4)
            self.assertFalse(journal.documented(Stored(b"same\r", b"", b"last")))
            self.assertFalse(journal.documented(Stored(b"same\r", b"same", b"", b"last")))
            self.assertFalse(journal.documented(Stored(b"same\r", b"same\r", b"", b"last", b"last")))
            self.assertTrue(journal.documented(Stored(b"", b"same\r", b"last", b"same\r")))

    def test_volume_with_untracked_or_unverified_data_cannot_start_new_epoch(self):
        with TemporaryDirectory() as directory:
            marker = Path(directory) / "buffer"
            marker.touch()
            with self.assertRaisesRegex(RuntimeError, "without a drain journal"):
                initialize(directory, "a")
            marker.unlink()
            initialize(directory, "a")
            ledger = Path(directory) / ".collector-drain"
            with closing(Journal(ledger, "a")) as journal:
                journal.record(Counter({digest(b"event"): 1}))
                journal.move("draining")
            with self.assertRaisesRegex(RuntimeError, "unverified previous collector epoch"):
                initialize(directory, "b")
            with closing(Journal(ledger, "a")) as journal:
                self.assertEqual(journal.count(), 1)
                self.assertEqual(journal.state, "draining")
                journal.move("verified")
            initialize(directory, "b")
            with closing(Journal(ledger, "b")) as journal:
                self.assertEqual(journal.count(), 0)

    def test_drain_latch_remains_closed_until_admitted_request_finishes(self):
        gate = Gate()
        self.assertFalse(gate.enter())
        gate.healthy()
        self.assertTrue(gate.enter())
        gate.seal()
        gate.healthy()
        self.assertFalse(gate.enter())
        self.assertFalse(gate.drained())
        gate.leave()
        self.assertTrue(gate.drained())

    def test_checkpoint_releases_only_after_matching_replay(self):
        with TemporaryDirectory() as directory:
            store = Store(directory, "pod", "volume")
            store.initialize()
            drain = Drain(store)
            initial = dict(received=7, accepted=7, delivered=3, queued=4, buffered=400, discarded=0, errors=0)
            _, snapshot = drain.observe(store.read(), ("before", 0), initial)
            self.assertEqual((snapshot.accepted, snapshot.delivered), (7, 3))
            after = dict(initial, received=0, accepted=0, delivered=0)
            drain.observe(snapshot, ("after", 1), after)
            self.assertEqual(drain.observe(snapshot, ("after", 1), dict(after, delivered=4, queued=0, buffered=0))[0], "ready")

    def test_checkpoint_remains_held_after_partial_replay_or_terminal_error(self):
        with TemporaryDirectory() as directory:
            store = Store(directory, "pod", "volume")
            store.initialize()
            drain = Drain(store)
            initial = dict(received=7, accepted=7, delivered=3, queued=4, buffered=400, discarded=0, errors=0)
            _, snapshot = drain.observe(store.read(), ("before", 0), initial)
            after = dict(initial, received=0, accepted=0, delivered=2, queued=0, buffered=0)
            self.assertEqual(drain.observe(snapshot, ("after", 1), after)[0], "checkpoint_replay_mismatch")
            self.assertEqual(drain.observe(snapshot, ("before", 0), dict(initial, discarded=2))[0], "terminal_error")
            self.assertEqual(drain.observe(snapshot, ("twice-restarted", 2), after)[0], "unexpected_vector_generation")

    def test_checkpoint_rejects_unsafe_volume_adoption_and_corrupt_state(self):
        with TemporaryDirectory() as directory:
            volume = Path(directory)
            store = Store(volume, "pod", "volume")
            legacy = volume / ".collector-drain"
            legacy.mkdir()
            with self.assertRaisesRegex(ValueError, "existing data"):
                store.initialize()
            legacy.rmdir()
            store.initialize()
            with self.assertRaisesRegex(ValueError, "unverified previous collector"):
                Store(volume, "replacement", "volume").initialize()
            store.path.write_text(store.path.read_text().replace('"accepted":0', '"accepted":1'))
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                store.read()
