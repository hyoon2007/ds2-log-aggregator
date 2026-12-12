#!/usr/bin/env python3
"""Run the rendered Vector pipeline on loopback against a disposable Moto S3 server."""
import argparse
import base64
import http.client
from contextlib import ExitStack
import datetime as dt
import gzip
import io
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import archive


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def launch(stack, args, log):
    process = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT)
    def stop():
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    stack.callback(stop)
    return process


def listening(process, p, log):
    for _ in range(200):
        if process.poll() is not None:
            raise RuntimeError(log.read_text()[-4000:])
        try:
            with socket.create_connection(("127.0.0.1", p), timeout=.2):
                return
        except OSError:
            time.sleep(.1)
    raise RuntimeError(f"startup timeout: {log}")


def rendered():
    chart = ROOT / "deploy/charts/aggregator"
    configs = []
    for overlay in (None, ROOT / "deploy/values/customer-fixed.yaml"):
        args = [str(chart), "--kube-version", "1.32.0"]
        expected = ["ConfigMap", "Service", "Service", "StatefulSet"]
        if overlay is not None:
            args += ["-f", str(overlay), "--set-string", "certificate.dnsName=logs.customer.example"]
            expected.insert(0, "Certificate")
        subprocess.run(["helm", "lint", "--strict", *args], check=True)
        docs = list(yaml.safe_load_all(subprocess.check_output(["helm", "template", "aggregator", *args])))
        assert sorted(d["kind"] for d in docs) == expected
        spec = next(d["spec"] for d in docs if d["kind"] == "StatefulSet")
        assert spec["replicas"] == 2 and spec["volumeClaimTemplates"][0]["spec"]["accessModes"] == ["ReadWriteOnce"]
        assert set(spec["persistentVolumeClaimRetentionPolicy"].values()) == {"Retain"}
        assert spec["template"]["spec"]["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        config = yaml.safe_load(next(d["data"]["vector.yaml"] for d in docs if d["kind"] == "ConfigMap"))
        configs.append(config)
    return configs[0]


def check_validation(p, context, s3, values):
    auth = "Basic " + base64.b64encode(b"local-test:test-only").decode()
    def submit(body, path="/ds2", encoding=None):
        conn = http.client.HTTPSConnection("localhost", p, context=context, timeout=12)
        headers = {"Authorization": auth}
        if encoding:
            headers["Content-Encoding"] = encoding
        try:
            conn.request("POST", path, body, headers)
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            conn.close()
    start = archive.now()
    samples = [b'{"access_validation":true}', b"0,access_validation", b"L" * (1024 * 1024)]
    assert submit(samples[0]) == 200
    assert submit(gzip.compress(samples[1]), encoding="gzip") == 200
    assert submit(gzip.compress(samples[2] + b"\n"), encoding="gzip") == 200
    assert submit(b"test", path="/ds2/wrong") == 404
    invalid = submit(b"invalid", encoding="gzip")
    empty = submit(b"")
    assert 400 <= invalid < 500, invalid
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        stored = {line for o in archive.objects(s3, values["bucket"], values["stream"], start, archive.now())
                  for line in archive.lines(s3, values["bucket"], o["Key"])}
        if all(sample in stored for sample in samples):
            print(f"Validation samples and 1 MiB line preserved; invalid gzip HTTP {invalid}, empty HTTP {empty}")
            return
        time.sleep(.5)
    raise AssertionError("missing or altered validation/large-line payload")


def test(tmp, vector):
    os.environ.update(AWS_ACCESS_KEY_ID="local-writer", AWS_SECRET_ACCESS_KEY="local-test",
                      AWS_EC2_METADATA_DISABLED="true", AWS_CONFIG_FILE=str(tmp / "no-config"),
                      AWS_SHARED_CREDENTIALS_FILE=str(tmp / "no-creds"), NO_PROXY="localhost,127.0.0.1",
                      DS2_USERNAME="local-test", DS2_PASSWORD="test-only", KUBECONFIG=str(tmp / "no-kube"))
    for key in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN", "AWS_ENDPOINT_URL",
                "AWS_ENDPOINT_URL_S3", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        os.environ.pop(key, None)
    baseline = rendered()
    version = yaml.safe_load((ROOT / "deploy/charts/aggregator/Chart.yaml").read_text())["appVersion"]
    assert subprocess.check_output([vector, "--version"], text=True).startswith("vector " + version + " ")
    s3port = port()
    values = yaml.safe_load((ROOT / "deploy/charts/aggregator/values.yaml").read_text())
    values.update(endpoint=f"http://127.0.0.1:{s3port}", signingRegion="us-east-1")
    cert, key = tmp / "tls.crt", tmp / "tls.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-keyout", str(key), "-out", str(cert)], check=True, stderr=subprocess.DEVNULL)
    context = ssl.create_default_context(cafile=str(cert))
    (tmp / "basic").mkdir()
    for field in ("username", "password"):
        (tmp / "basic" / field).write_text(os.environ["DS2_" + field.upper()])
    with ExitStack() as stack:
        logpath = tmp / "s3.log"
        s3log = stack.enter_context(logpath.open("w"))
        server = launch(stack, [sys.executable, str(ROOT / "tests/local_s3.py"), str(s3port), str(tmp / "puts.jsonl")], s3log)
        listening(server, s3port, logpath)
        s3 = archive.reader(values)
        s3.create_bucket(Bucket=values["bucket"])
        for mode in ("time", "size"):
            receiver = port()
            cfg = yaml.safe_load(yaml.safe_dump(baseline))
            cfg["data_dir"] = str(tmp / f"data-{mode}")
            Path(cfg["data_dir"]).mkdir()
            cfg["secret"]["ds2"]["path"] = str(tmp / "basic")
            src = cfg["sources"]["ds2"]
            src["address"] = f"127.0.0.1:{receiver}"
            src["tls"].update(crt_file=str(cert), key_file=str(key))
            sink = cfg["sinks"]["archive"]
            sink.update(endpoint=values["endpoint"], region=values["signingRegion"])
            sink["buffer"]["max_size"] = 300_000_000
            sink["batch"].update(max_bytes=50_000_000 if mode == "time" else 16000,
                                 timeout_secs=5 if mode == "time" else 15)
            cfgfile = tmp / f"{mode}.yaml"
            cfgfile.write_text(yaml.safe_dump(cfg))
            subprocess.run([vector, "validate", "--no-environment", str(cfgfile)], check=True)
            logpath = tmp / f"vector-{mode}.log"
            log = stack.enter_context(logpath.open("w"))
            proc = launch(stack, [vector, "--config", str(cfgfile)], log)
            listening(proc, receiver, logpath)
            url = f"https://localhost:{receiver}/ds2"
            denied = archive.post(url, b"denied\n", "Basic bm9uZTpub25l", context)
            assert denied["status"] in (401, 403), denied
            run_dir = tmp / mode
            start = archive.now()
            archive.send(run_dir, mode, values, url, context=context, padding=0 if mode == "time" else 1000)
            report = archive.reconcile(run_dir, values, s3, timeout=35, settle=1)
            assert report["passed"], report
            objects = report["objects"]
            # Keep the exact compressed response bodies before the negative control overwrites a key.
            artifacts = run_dir / "objects"
            artifacts.mkdir()
            for obj in objects:
                body = s3.get_object(Bucket=values["bucket"], Key=obj["key"])["Body"]
                try:
                    (artifacts / Path(obj["key"]).name).write_bytes(body.read())
                finally:
                    body.close()
            ack = [dt.datetime.fromisoformat(json.loads(l)["response_at"])
                   for l in (run_dir / "responses.jsonl").read_text().splitlines()]
            paths = {f"/{values['bucket']}/{o['key']}" for o in objects}
            puts = [r for line in (tmp / "puts.jsonl").read_text().splitlines()
                    if (r := json.loads(line))["path"] in paths]
            assert len(puts) == len(paths) and {r["path"] for r in puts} == paths
            completed = [dt.datetime.fromisoformat(r["completed"]) for r in puts]
            first = min(completed)
            print(f"{mode}: {len(ack)} HTTP 200, {report['stored_unique']} records, {len(objects)} PUTs, "
                  f"last response {(max(ack)-start).total_seconds():.3f}s, "
                  f"first/last PUT {(first-start).total_seconds():.3f}/{(max(completed)-start).total_seconds():.3f}s")
            if mode == "time":
                assert len(objects) == 1 and first >= start + dt.timedelta(seconds=3)
                check_validation(receiver, context, s3, values)
            else:
                assert len(objects) >= 2 and first < start + dt.timedelta(seconds=13)
        # Event-time retrieval across KST midnight with delayed arrival in the next UTC prefix.
        v = dict(values, stream="lookup")
        sample = b'{"reqTimeSec":"1735657199","id":"before"}\n{"reqTimeSec":"1735657200","id":"after"}\n'
        s3.put_object(Bucket=v["bucket"], Key="ds2/lookup/ingest_date=2024-12-31/hour=15/test.log.gz",
                      Body=gzip.compress(sample))
        out = io.BytesIO()
        assert archive.lookup(s3, v, "2024-12-31T23:59:59", "2025-01-01T00:00:00", 1, out) == 1
        assert out.getvalue() == sample.splitlines(keepends=True)[0]
        # Reconciliation must fail for missing, duplicated and modified accepted records.
        original = report["objects"][0]
        raw = list(archive.lines(s3, v["bucket"], original["key"]))
        assert len(raw) >= 3
        corrupt = [raw[0], raw[0], raw[1].replace(b"DS2", b"XXX"), *raw[3:]]
        s3.put_object(Bucket=v["bucket"], Key=original["key"], Body=gzip.compress(b"\n".join(corrupt) + b"\n"))
        failed = tmp / "negative"
        failed.mkdir()
        for name in ("expected.json", "responses.jsonl"):
            shutil.copyfile(tmp / "size" / name, failed / name)
        bad = archive.reconcile(failed, values, s3, timeout=0)
        assert not bad["passed"] and bad["approved_missing"] and bad["duplicates"] and bad["mismatched"]
        print("KST boundary, delayed prefix and negative reconciliation passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--vector", default=shutil.which("vector") or "vector")
    parser.add_argument("--evidence-dir", type=Path)
    a = parser.parse_args()
    if a.evidence_dir:
        a.evidence_dir.mkdir(mode=0o700)
        test(a.evidence_dir.resolve(), a.vector)
    else:
        with tempfile.TemporaryDirectory() as folder:
            test(Path(folder), a.vector)
