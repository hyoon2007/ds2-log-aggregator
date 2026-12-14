"""Read the Pod lifecycle and release only this Pod's archive hold label."""

from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener
import json
import ssl

STATE = "lifecycle.apps.kruise.io/state"
HOLD = "ds2.aggregator.io/await-archive"


class Pod:
    def __init__(self, host, namespace, name, uid, workload, auth_dir):
        base = f"{host}/api/v1/namespaces/{namespace}"
        self.url = f"{base}/pods/{name}"
        self.claim_url = f"{base}/persistentvolumeclaims/data-{name}"
        self.uid, self.workload = uid, workload
        credentials = Path(auth_dir)
        self.token = credentials / "token"
        tls = ssl.create_default_context(cafile=str(credentials / "ca.crt"))
        self.opener = build_opener(ProxyHandler({}), HTTPSHandler(context=tls))

    def request(self, method, body=None, *, url=None):
        headers = {"Authorization": "Bearer " + self.token.read_text().strip()}
        if body is not None:
            headers["Content-Type"] = "application/json-patch+json"
            body = json.dumps(body).encode()
        with self.opener.open(Request(url or self.url, method=method, headers=headers, data=body), timeout=4) as result:
            return json.load(result)

    def read_pod(self):
        pod = self.request("GET")
        metadata = pod["metadata"]
        owners = [owner for owner in metadata.get("ownerReferences", []) if owner.get("controller")]
        if (metadata["uid"] != self.uid or len(owners) != 1 or
                owners[0]["kind"] != "StatefulSet" or owners[0]["name"] != self.workload or
                not owners[0]["apiVersion"].startswith("apps.kruise.io/")):
            raise ValueError("unexpected collector identity")
        return pod

    def read(self):
        return self.read_pod()["metadata"]

    def pvc_uid(self):
        return self.request("GET", url=self.claim_url)["metadata"]["uid"]

    @staticmethod
    def vector_generation(pod):
        vector, = (status for status in pod.get("status", {}).get("containerStatuses", []) if status["name"] == "vector")
        return vector["containerID"], vector["restartCount"]

    def release(self, *, generation=None):
        pod = self.read_pod()
        if generation is not None and self.vector_generation(pod) != generation:
            raise ValueError("Vector generation changed before releasing drain hold")
        metadata = pod["metadata"]
        labels = metadata.get("labels", {})
        if metadata.get("deletionTimestamp") or labels.get(STATE) != "PreparingDelete":
            return
        if HOLD not in labels:
            return
        if labels[HOLD] != "true":
            raise ValueError("unexpected lifecycle hold value")
        def label(key):
            return "/metadata/labels/" + key.replace("~", "~0").replace("/", "~1")
        self.request("PATCH", [
            {"op": "test", "path": "/metadata/uid", "value": self.uid},
            {"op": "test", "path": "/metadata/resourceVersion", "value": metadata["resourceVersion"]},
            {"op": "test", "path": label(STATE), "value": "PreparingDelete"},
            {"op": "test", "path": label(HOLD), "value": "true"},
            {"op": "remove", "path": label(HOLD)},
        ])


def reconcile(gate, journal, archive, pod, logger, stop, *, interval=2):
    previously_waiting = None
    while not stop.is_set():
        try:
            metadata = pod.read()
            phase = metadata.get("labels", {}).get(STATE)
            if phase == "PreparingDelete" or metadata.get("deletionTimestamp"):
                gate.seal()
                journal.move("draining")
            elif phase == "Normal" and metadata.get("labels", {}).get(HOLD) == "true":
                gate.healthy()
            else:
                gate.unavailable()
            if phase == "PreparingDelete" and gate.drained():
                if journal.state != "verified":
                    submitted = journal.count()
                    complete = journal.documented(archive)
                    if not complete:
                        message = ("awaiting_archive", submitted)
                        if previously_waiting != message:
                            logger.info("awaiting_archive submitted_records=%d", message[1])
                        previously_waiting = message
                        stop.wait(interval)
                        continue
                    journal.move("verified")
                    logger.info("archive_verified submitted_records=%d", submitted)
                pod.release()
                previously_waiting = None
        except Exception as error:
            gate.unavailable()
            # Never log a request, credentials, or the cloud API's response body.
            label = type(error).__name__
            if isinstance(error, HTTPError):
                label += f":{error.code}"
            if previously_waiting != label:
                logger.warning("retaining_collector_hold reason=%s", label)
            previously_waiting = label
        stop.wait(interval)
