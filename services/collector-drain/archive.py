"""Keep the intake journal on the Vector PVC and reconcile it with stored records."""

from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from threading import Lock
import fcntl
import gzip
import sqlite3


def initialize(volume, uid):
    """Run before Vector starts so an older, untracked buffer cannot be adopted."""
    volume = Path(volume)
    ledger = volume / ".collector-drain"
    if not (ledger / "intake.sqlite").is_file():
        unexpected = {entry.name for entry in volume.iterdir()} - {"lost+found"}
        if unexpected:
            raise RuntimeError("the volume contains data without a drain journal")
    journal = Journal(ledger, uid)
    journal.close()


def digest(record):
    return sha256(record).digest()


def utc():
    return datetime.now(timezone.utc)


class Journal:
    def __init__(self, directory, uid):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock_file = (self.directory / "writer.lock").open("ab")
        fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.lock = Lock()
        self.connection = sqlite3.connect(self.directory / "intake.sqlite", check_same_thread=False)
        self.connection.execute("PRAGMA synchronous = FULL")
        self.connection.execute("PRAGMA journal_mode = WAL")
        self.connection.execute("PRAGMA temp_store = FILE")
        try:
            self._begin_epoch(uid)
        except BaseException:
            self.close()
            raise

    def _begin_epoch(self, uid):
        with self.connection:
            self.connection.execute("""CREATE TABLE IF NOT EXISTS epoch(
                slot INTEGER PRIMARY KEY CHECK(slot=1), uid TEXT NOT NULL,
                opened TEXT NOT NULL, state TEXT NOT NULL)""")
            self.connection.execute("""CREATE TABLE IF NOT EXISTS expected(
                digest BLOB PRIMARY KEY, copies INTEGER NOT NULL)""")
            previous = self.connection.execute("SELECT uid, opened, state FROM epoch").fetchone()
            if previous is not None and previous[0] != uid:
                if previous[2] != "verified":
                    raise RuntimeError("this volume has an unverified previous collector epoch")
                self.connection.execute("DELETE FROM expected")
                self.connection.execute("DELETE FROM epoch")
                previous = None
            if previous is None:
                self.connection.execute("INSERT INTO epoch VALUES(1, ?, ?, 'active')", (uid, utc().isoformat()))
            self.opened, self.state = self.connection.execute("SELECT opened,state FROM epoch").fetchone()

    def record(self, records):
        with self.lock, self.connection:
            if self.state == "verified":
                raise RuntimeError("collector journal is already sealed")
            self.connection.executemany("""
                INSERT INTO expected VALUES(?,?)
                ON CONFLICT(digest) DO UPDATE SET copies=copies+excluded.copies
            """, records.items())

    def move(self, state):
        with self.lock:
            if self.state == "verified":
                return
            with self.connection:
                self.connection.execute("UPDATE epoch SET state=? WHERE slot=1", (state,))
            self.state = state

    def count(self):
        with self.lock:
            return self.connection.execute("SELECT COALESCE(SUM(copies), 0) FROM expected").fetchone()[0]

    def documented(self, archive):
        # Keep both multisets in SQLite. Only one batch of records is held in
        # memory, so a collector's historical volume does not cap the proof.
        with self.lock, self.connection:
            self.connection.execute("CREATE TEMP TABLE IF NOT EXISTS stored(digest BLOB PRIMARY KEY, copies INTEGER)")
            self.connection.execute("DELETE FROM stored")
            for records in archive.records(self.opened):
                self.connection.executemany("""
                    INSERT INTO stored VALUES(?,?)
                    ON CONFLICT(digest) DO UPDATE SET copies=copies+excluded.copies
                """, records.items())
            mismatch = self.connection.execute("""
                SELECT 1 FROM expected LEFT JOIN stored USING(digest)
                  WHERE expected.copies != COALESCE(stored.copies, 0)
                UNION ALL
                SELECT 1 FROM stored LEFT JOIN expected USING(digest)
                  WHERE expected.digest IS NULL
                LIMIT 1
            """).fetchone()
            self.connection.execute("DELETE FROM stored")
            return mismatch is None

    def close(self):
        self.connection.close()
        self._lock_file.close()


class ObjectArchive:
    def __init__(self, s3, bucket, stream, uid, *, max_line_bytes=32 * 1024 * 1024):
        self.s3 = s3
        self.bucket = bucket
        self.stream = stream
        self.uid = uid
        self.max_line_bytes = max_line_bytes

    def records(self, opened):
        hour = datetime.fromisoformat(opened).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
        now = utc() + timedelta(hours=1)
        batch = Counter()
        while hour <= now:
            partition = hour.strftime("ingest_date=%Y-%m-%d/hour=%H")
            prefix = f"ds2/{self.stream}/{partition}/collector={self.uid}/"
            pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
            for page in pages:
                for obj in page.get("Contents", []):
                    if not obj["Key"].endswith(".log.gz"):
                        continue
                    reply = self.s3.get_object(Bucket=self.bucket, Key=obj["Key"], IfMatch=obj["ETag"])
                    with reply["Body"] as body, gzip.GzipFile(fileobj=body) as lines:
                        while line := lines.readline(self.max_line_bytes + 2):
                            if len(line) > self.max_line_bytes + 1 or not line.endswith(b"\n"):
                                raise ValueError("stored record exceeded the verifier's framing limit")
                            batch[digest(line[:-1])] += 1
                            if len(batch) >= 1024:
                                yield batch
                                batch = Counter()
            hour += timedelta(hours=1)
        if batch:
            yield batch
