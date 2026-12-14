"""Durable ownership and aggregate drain state on the Vector PVC."""

from dataclasses import asdict, dataclass
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def canonical(fields):
    return json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()


@dataclass(frozen=True)
class Checkpoint:
    pod_uid: str
    pvc_uid: str
    phase: str = "active"
    vector_id: str = ""
    accepted: int = 0
    delivered: int = 0
    version: int = 1

    @property
    def pending(self):
        return self.accepted - self.delivered

    def validate(self):
        strings = (self.pod_uid, self.pvc_uid, self.vector_id, self.phase)
        numbers = (self.accepted, self.delivered, self.version)
        if (any(type(value) is not str for value in strings) or not self.pod_uid or not self.pvc_uid
                or any(type(value) is not int for value in numbers) or self.version != 1
                or not 0 <= self.delivered <= self.accepted
                or self.phase not in ("active", "draining", "verified")):
            raise ValueError("invalid drain checkpoint fields")
        if self.phase == "active" and (self.vector_id or self.accepted or self.delivered):
            raise ValueError("active checkpoint contains a drain snapshot")
        if self.phase != "active" and not self.vector_id:
            raise ValueError("drain snapshot has no Vector identity")


class Store:
    def __init__(self, volume, pod_uid, pvc_uid):
        self.volume = Path(volume)
        self.path = self.volume / "drain-checkpoint.json"
        self.pod_uid = pod_uid
        self.pvc_uid = pvc_uid

    def read(self, *, previous_owner=False):
        with self.path.open("rb") as file:
            payload = file.read(4097)
        if len(payload) > 4096:
            raise ValueError("drain checkpoint is too large")
        envelope = json.loads(payload)
        if not isinstance(envelope, dict) or set(envelope) != {"state", "sha256"}:
            raise ValueError("invalid drain checkpoint envelope")
        state, digest = envelope["state"], envelope["sha256"]
        if not isinstance(state, dict) or not isinstance(digest, str) or not digest.isascii():
            raise ValueError("invalid drain checkpoint data")
        if not compare_digest(sha256(canonical(state)).hexdigest(), digest):
            raise ValueError("drain checkpoint checksum mismatch")
        try:
            record = Checkpoint(**state)
        except TypeError as error:
            raise ValueError("invalid drain checkpoint fields") from error
        record.validate()
        if record.pvc_uid != self.pvc_uid or (not previous_owner and record.pod_uid != self.pod_uid):
            raise ValueError("drain checkpoint belongs to another pod or PVC")
        return record

    def write(self, record):
        record.validate()
        if (record.pod_uid, record.pvc_uid) != (self.pod_uid, self.pvc_uid):
            raise ValueError("refusing to write a foreign drain checkpoint")
        state = asdict(record)
        envelope = {"state": state, "sha256": sha256(canonical(state)).hexdigest()}
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.volume, prefix=".checkpoint-", delete=False) as file:
                temporary = Path(file.name)
                file.write(canonical(envelope) + b"\n")
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(self.path)
            descriptor = os.open(self.volume, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def initialize(self):
        try:
            previous = self.read(previous_owner=True)
        except FileNotFoundError:
            # An interrupted first commit can leave only an abandoned temporary file.
            for entry in self.volume.iterdir():
                if entry.name != "lost+found" and not entry.name.startswith(".checkpoint-"):
                    raise ValueError("PVC has existing data without a checkpoint; use a fresh PVC") from None
        else:
            if previous.pod_uid == self.pod_uid:
                return
            if previous.phase != "verified":
                raise ValueError("PVC belongs to an unverified previous collector")
        self.write(Checkpoint(self.pod_uid, self.pvc_uid))
