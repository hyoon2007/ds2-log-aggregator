"""Entrypoint for the opt-in collector drain sidecar."""

from pathlib import Path
from threading import Event
import logging
import os
import signal
import sys

import boto3
from botocore.config import Config

from archive import Journal, ObjectArchive, initialize
from aggregate import reconcile as reconcile_checkpoint
from checkpoint import Store
from control import Pod, reconcile
from gateway import Gate, serve


def collector_pod(env):
    return Pod("https://kubernetes.default.svc", env["DS2_NAMESPACE"], env["DS2_POD_NAME"],
               env["DS2_POD_UID"], env["DS2_WORKLOAD"], "/etc/ds2/kube")


def journal_archive(env):
    env.setdefault("SQLITE_TMPDIR", "/state/.collector-drain")
    storage = Path("/etc/ds2/read")
    s3 = boto3.client("s3", endpoint_url=env["DS2_S3_ENDPOINT"], region_name=env["DS2_S3_REGION"],
                      aws_access_key_id=(storage / "access_key").read_text(),
                      aws_secret_access_key=(storage / "secret_key").read_text(),
                      config=Config(connect_timeout=4, read_timeout=12, signature_version="s3v4",
                                    retries={"max_attempts": 1},
                                    s3={"addressing_style": env["DS2_S3_ADDRESS_STYLE"]}))
    uid = env["DS2_POD_UID"]
    return Journal(Path("/state/.collector-drain"), uid), ObjectArchive(s3, env["DS2_S3_BUCKET"], env["DS2_STREAM"], uid)


def main(*, checkpoint=False):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logger = logging.getLogger("collector-drain")
    env = os.environ
    pod = collector_pod(env)
    intake_backlog = None
    if checkpoint:
        max_inflight = int(env.get("DS2_MAX_INFLIGHT", "0"))
        if max_inflight < 0:
            raise ValueError("DS2_MAX_INFLIGHT must be nonnegative")
        if "DS2_INTAKE_BACKLOG" in env:
            intake_backlog = int(env["DS2_INTAKE_BACKLOG"])
        store = Store("/state", pod.uid, pod.pvc_uid())
        try:
            sealed = store.read().phase != "active"
        except (OSError, ValueError):
            sealed = True
        gate = Gate(sealed=sealed, max_inflight=max_inflight or None)
        journal = None
    else:
        journal, archive = journal_archive(env)
        gate = Gate(sealed=journal.state != "active")
    basic = Path("/etc/ds2/basic")
    serve(gate, journal, logger, path=env["DS2_PATH"], username=(basic / "username").read_bytes(),
          password=(basic / "password").read_bytes(), cert="/etc/ds2/tls/tls.crt",
          key="/etc/ds2/tls/tls.key", vector_port=8444, intake_backlog=intake_backlog,
          intake_protocol=env.get("DS2_INTAKE_PROTOCOL", "https"))
    stop = Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    if checkpoint:
        reconcile_checkpoint(gate, store, pod, logger, stop)
    else:
        reconcile(gate, journal, archive, pod, logger, stop)


if __name__ == "__main__":
    if sys.argv[1:] == ["initialize"]:
        initialize("/state", os.environ["DS2_POD_UID"])
    elif sys.argv[1:] == ["initialize-checkpoint"]:
        pod = collector_pod(os.environ)
        Store("/state", pod.uid, pod.pvc_uid()).initialize()
    elif sys.argv[1:] == ["checkpoint"]:
        main(checkpoint=True)
    elif len(sys.argv) == 1:
        main()
    else:
        raise SystemExit("unknown collector-drain command")
