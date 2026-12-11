"""Focused checks for the persistent proof and the ingress gate."""

from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import gzip
import unittest

from archive import Journal, digest, initialize
from gateway import Gate, record_counts


class Stored:
    def __init__(self, *records):
        self.contents = Counter(digest(record) for record in records)

    def records(self, _):
        yield self.contents


class Safety(unittest.TestCase):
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
