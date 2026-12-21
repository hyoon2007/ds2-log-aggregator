"""Synthetic POST ledger, S3 reconciliation and KST event-time lookup."""
import base64
import collections
import concurrent.futures
import datetime as dt
import decimal
import gzip
import hashlib
import http.client
import json
import os
import re
import ssl
import time
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.session import Session

UTC = dt.timezone.utc
KST = dt.timezone(dt.timedelta(hours=9))


def now():
    return dt.datetime.now(UTC)


def encode(record):
    return json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode()


def digest(line):
    return hashlib.sha256(line).hexdigest()


def reader(values, credentials=None):
    create_client = boto3.client
    if credentials:
        # The explicit Object Storage keys are independent of the workstation's AWS profile.
        session = Session(session_vars={"profile": (None, None, None, None)})
        create_client = boto3.Session(botocore_session=session).client
    return create_client("s3", endpoint_url=values["endpoint"], region_name=values["signingRegion"],
                         config=Config(signature_version="s3v4", s3={"addressing_style":
                                       "path" if values["forcePathStyle"] else "virtual"}), **(credentials or {}))


def objects(s3, bucket, stream, start, end):
    hour = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    while hour <= end:
        prefix = hour.strftime(f"ds2/{stream}/ingest_date=%Y-%m-%d/hour=%H/")
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            yield from page.get("Contents", [])
        hour += dt.timedelta(hours=1)


def lines(s3, bucket, key):
    body = s3.get_object(Bucket=bucket, Key=key)["Body"]
    try:
        with gzip.GzipFile(fileobj=body) as stream:
            for line in stream:
                yield line.removesuffix(b"\n")
    finally:
        body.close()


def post(url, payload, authorization, context=None):
    target = urlsplit(url)
    if target.scheme != "https" or target.username or target.query or target.fragment:
        raise ValueError("expected a plain HTTPS endpoint URL")
    conn = http.client.HTTPSConnection(target.hostname, target.port, timeout=45,
                                       context=context or ssl.create_default_context())
    started = now()
    try:
        conn.request("POST", target.path, gzip.compress(payload), {
            "Content-Type": "application/octet-stream", "Content-Encoding": "gzip",
            "Authorization": authorization})
        response = conn.getresponse()
        status, error = response.status, None
        response.read()
    except (OSError, http.client.HTTPException) as exc:
        status, error = None, type(exc).__name__
    finally:
        conn.close()
    return dict(sent_at=started.isoformat(), response_at=now().isoformat(), status=status, error=error)


def send(run_dir, run_id, values, url, *, context=None, requests=8, records=3, padding=0, parallel_requests=8):
    run_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    started = now()
    credentials = os.environ["DS2_USERNAME"] + ":" + os.environ["DS2_PASSWORD"]
    authorization = "Basic " + base64.b64encode(credentials.encode()).decode()
    expected, bodies = {}, {}
    for req in range(requests):
        batch = []
        for n in range(records):
            rid = f"{req}-{n}"
            line = encode(dict(run_id=run_id, record_id=rid, reqTimeSec=str(int(started.timestamp())),
                               message="Synthetic DS2 " + "x" * padding))
            expected[rid] = {"request": req, "sha256": digest(line)}
            batch.append(line)
        bodies[req] = b"\n".join(batch) + b"\n"
    ledger = dict(run_id=run_id, started=started.isoformat(), target=identity(values),
                  url=url, expected=expected)
    (run_dir / "expected.json").write_text(json.dumps(ledger))
    with (run_dir / "responses.jsonl").open("x") as log, concurrent.futures.ThreadPoolExecutor(
            max_workers=parallel_requests) as pool:
        futures = {pool.submit(post, url, body, authorization, context): req for req, body in bodies.items()}
        for future in concurrent.futures.as_completed(futures):
            log.write(json.dumps(dict(request=futures[future], **future.result())) + "\n")
            log.flush()


def identity(v):
    return {k: v[k] for k in ("environment", "bucket", "endpoint", "signingRegion", "stream")}


def reconcile(run_dir, values, s3, timeout=360, settle=3, *, require_merge=True):
    ledger = json.loads((run_dir / "expected.json").read_text())
    if identity(values) != ledger["target"]:
        raise ValueError("environment, bucket, endpoint or stream differs from the sender ledger")
    responses = [json.loads(l) for l in (run_dir / "responses.jsonl").read_text().splitlines()]
    accepted = {r["request"] for r in responses if r["status"] == 200}
    expected = ledger["expected"]
    seen = collections.Counter()
    mismatch, extra, visited = set(), set(), set()
    observations = []
    started = dt.datetime.fromisoformat(ledger["started"])
    deadline = time.monotonic() + timeout
    complete_since = None
    while True:
        for obj in objects(s3, values["bucket"], values["stream"], started, now()):
            key = obj["Key"]
            if key in visited:
                continue
            first_seen = now().isoformat()
            in_object = []
            for line in lines(s3, values["bucket"], key):
                try:
                    rec = json.loads(line)
                except (ValueError, UnicodeError):
                    continue  # Structured DS2 and other runs can share the hour.
                if not isinstance(rec, dict) or rec.get("run_id") != ledger["run_id"]:
                    continue
                rid = rec.get("record_id")
                if rid not in expected:
                    extra.add(str(rid))
                    continue
                in_object.append(rid)
                seen[rid] += 1
                if digest(line) != expected[rid]["sha256"]:
                    mismatch.add(rid)
            if in_object:
                observations.append(dict(key=key, last_modified=obj["LastModified"].isoformat(),
                                         first_listed_at=first_seen, records=in_object))
                complete_since = None
            visited.add(key)
        missing = set(expected) - seen.keys()
        clock = time.monotonic()
        if not missing:
            complete_since = complete_since or clock
            if clock - complete_since >= settle:
                break
        if clock >= deadline:
            break
        time.sleep(min(1, deadline - clock))
    merged = any(len({expected[r]["request"] for r in o["records"]}) > 1 for o in observations)
    report = dict(run_id=ledger["run_id"], checked_at=now().isoformat(),
                  http_200=len(accepted), requests=len({r["request"] for r in expected.values()}),
                  expected=len(expected), stored_unique=len(seen), objects=observations, merged=merged,
                  approved_missing=sorted(r for r in missing if expected[r]["request"] in accepted),
                  unapproved_missing=sorted(r for r in missing if expected[r]["request"] not in accepted),
                  duplicates={r: n - 1 for r, n in seen.items() if n > 1},
                  mismatched=sorted(mismatch), unexpected=sorted(extra))
    report["passed"] = (report["http_200"] == report["requests"] and not missing and
                        not (report["duplicates"] or mismatch or extra) and (merged or not require_merge))
    (run_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def lookup(s3, values, start, end, lag_minutes, output, field="reqTimeSec", column=None, delimiter="\t"):
    def kst(value):
        t = dt.datetime.fromisoformat(value)
        if t.tzinfo is not None:
            raise ValueError("supply local KST timestamps without an offset")
        return t.replace(tzinfo=KST).astimezone(UTC)
    first, last = kst(start), kst(end)
    if last <= first or lag_minutes < 0:
        raise ValueError("invalid KST interval or arrival margin")
    margin = dt.timedelta(minutes=lag_minutes)
    count = 0
    for obj in objects(s3, values["bucket"], values["stream"], first - margin, last + margin):
        for line in lines(s3, values["bucket"], obj["Key"]):
            if line in (b"0,access_validation", b'{"access_validation":true}'):
                continue
            if column is None:
                record = json.loads(line)
                if record.get("access_validation") is True and field not in record:
                    continue
                stamp = record[field]
            else:
                stamp = line.decode().split(delimiter)[column]
            seconds = decimal.Decimal(str(stamp))
            if decimal.Decimal(str(first.timestamp())) <= seconds < decimal.Decimal(str(last.timestamp())):
                output.write(line + b"\n")
                count += 1
    return count


def valid_run_id(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value):
        raise ValueError("invalid run ID")
    return value
