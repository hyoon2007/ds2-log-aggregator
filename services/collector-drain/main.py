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
from control import Pod, reconcile
from gateway import Gate, serve


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logger = logging.getLogger("collector-drain")
    env = os.environ
    env.setdefault("SQLITE_TMPDIR", "/state/.collector-drain")
    uid = env["DS2_POD_UID"]
    storage = Path("/etc/ds2/read")
    s3 = boto3.client("s3", endpoint_url=env["DS2_S3_ENDPOINT"], region_name=env["DS2_S3_REGION"],
                      aws_access_key_id=(storage / "access_key").read_text(),
                      aws_secret_access_key=(storage / "secret_key").read_text(),
                      config=Config(connect_timeout=4, read_timeout=12, signature_version="s3v4",
                                    retries={"max_attempts": 1},
                                    s3={"addressing_style": env["DS2_S3_ADDRESS_STYLE"]}))
    journal = Journal(Path("/state/.collector-drain"), uid)
    gate = Gate(sealed=journal.state != "active")
    archive = ObjectArchive(s3, env["DS2_S3_BUCKET"], env["DS2_STREAM"], uid)
    pod = Pod("https://kubernetes.default.svc", env["DS2_NAMESPACE"], env["DS2_POD_NAME"], uid,
              env["DS2_WORKLOAD"], "/etc/ds2/kube")
    basic = Path("/etc/ds2/basic")
    serve(gate, journal, logger, path=env["DS2_PATH"], username=(basic / "username").read_bytes(),
          password=(basic / "password").read_bytes(), cert="/etc/ds2/tls/tls.crt",
          key="/etc/ds2/tls/tls.key", vector_port=8444)
    stop = Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    reconcile(gate, journal, archive, pod, logger, stop)


if __name__ == "__main__":
    if sys.argv[1:] == ["initialize"]:
        initialize("/state", os.environ["DS2_POD_UID"])
    elif len(sys.argv) == 1:
        main()
    else:
        raise SystemExit("unknown collector-drain command")
