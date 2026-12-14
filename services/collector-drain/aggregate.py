"""Decide collector deletion from Vector's native delivery metrics and one PVC snapshot."""

from collections import Counter
from dataclasses import replace
import re
from time import monotonic
from urllib.request import ProxyHandler, build_opener

from control import HOLD, STATE


METRIC = re.compile(r'^(vector_\w+)\{([^}]*)\}\s+(\S+)')
COMPONENT = re.compile(r'(?:^|,)component_id="(ds2|archive)"(?:,|$)')
SCRAPE = build_opener(ProxyHandler({}))
WAITING = {"matching_initial_counters", "waiting_for_delivery"}
COUNTERS = {
    "buffer_max_size_bytes", "buffer_size_bytes", "buffer_size_events", "component_received_events_total",
    "component_sent_events_total", "component_discarded_events_total", "component_errors_total",
}


def metrics():
    counters = Counter()
    with SCRAPE.open("http://127.0.0.1:9598/metrics", timeout=2) as response:
        data = response.read(1048577)
    if len(data) > 1048576:
        raise ValueError("Vector metrics response exceeds size limit")
    for line in data.decode().splitlines():
        match = METRIC.match(line)
        if not match:
            continue
        name, labels, value = match.groups()
        name = name.removeprefix("vector_")
        component = COMPONENT.search(labels)
        if component and name in COUNTERS:
            counters[name, component[1]] += int(float(value))
    if counters["buffer_max_size_bytes", "archive"] < 1:
        raise ValueError("Vector disk buffer capacity metric unavailable")
    received = counters["component_received_events_total", "ds2"]
    accepted = counters["component_sent_events_total", "ds2"]
    delivered = counters["component_sent_events_total", "archive"]
    queued = counters.get(("buffer_size_events", "archive"))
    buffered = counters.get(("buffer_size_bytes", "archive"))
    if (queued is None or buffered is None) and any((received, accepted, delivered, queued, buffered)):
        raise ValueError("Vector disk buffer usage metrics incomplete")
    return {
        "received": received, "accepted": accepted, "delivered": delivered,
        "queued": queued or 0, "buffered": buffered or 0,
        "discarded": sum(counters["component_discarded_events_total", name] for name in ("ds2", "archive")),
        "errors": counters["component_errors_total", "archive"],
    }


class Drain:
    def __init__(self, store):
        self.store = store
        self.replayed = None

    def observe(self, record, generation, counts):
        vector_id, restarts = generation
        if counts["errors"] or counts["discarded"]:
            return "terminal_error", record
        received, accepted, delivered = (counts[name] for name in ("received", "accepted", "delivered"))
        queued, buffered = counts["queued"], counts["buffered"]
        if record.phase == "active":
            if restarts:
                return "checkpoint_missing_after_restart", record
            if received != accepted or accepted != delivered + queued:
                return "matching_initial_counters", record
            record = replace(record, phase="draining", vector_id=vector_id, accepted=accepted, delivered=delivered)
            self.store.write(record)
        if restarts == 0 and vector_id == record.vector_id:
            if received != record.accepted or accepted != record.accepted:
                return "input_changed_after_checkpoint", record
            if delivered == record.accepted and queued == buffered == 0:
                return "ready", record
            return "waiting_for_delivery", record
        if restarts != 1 or vector_id == record.vector_id:
            return "unexpected_vector_generation", record
        if received or accepted:
            return "input_changed_after_restart", record
        if not delivered and queued == record.pending and buffered > 0:
            self.replayed = vector_id
        if delivered == record.pending and queued == buffered == 0:
            if record.pending == 0 or self.replayed == vector_id:
                return "ready", record
        if self.replayed == vector_id:
            return "waiting_for_delivery", record
        return "checkpoint_replay_mismatch", record


def reconcile(gate, store, pod, logger, stop, *, interval=0.5):
    drain = Drain(store)
    sealed_at = clean_at = None
    logged = None
    while not stop.is_set():
        issue = None
        try:
            snapshot = pod.read_pod()
            metadata = snapshot["metadata"]
            labels = metadata.get("labels", {})
            phase = labels.get(STATE)
            record = store.read()
            if phase == "PreparingDelete" or metadata.get("deletionTimestamp") or record.phase != "active":
                gate.seal()
            elif phase == "Normal" and labels.get(HOLD) == "true":
                gate.healthy()
            else:
                gate.unavailable()
            if phase == "PreparingDelete" and labels.get(HOLD) == "true" and gate.drained():
                sealed_at = sealed_at or monotonic()
                if record.phase == "verified":
                    pod.release()
                elif monotonic() - sealed_at >= 2:
                    generation = pod.vector_generation(snapshot)
                    reason, record = drain.observe(record, generation, metrics())
                    if reason == "ready":
                        clean_at = clean_at or monotonic()
                        if monotonic() - clean_at >= 4:
                            if generation != pod.vector_generation(pod.read_pod()) or store.read() != record:
                                raise ValueError("checkpoint or Vector generation changed before deletion")
                            store.write(replace(record, phase="verified"))
                            pod.release(generation=generation)
                            logger.info("archive_verified submitted_records=%d", record.accepted)
                    else:
                        clean_at = None
                        if reason not in WAITING:
                            issue = reason
            else:
                sealed_at = clean_at = None
        except Exception as error:
            gate.unavailable()
            clean_at = None
            issue = "observation_failed"
            if issue != logged:
                logger.warning("scale_down_hold_observation_failed error=%s", type(error).__name__)
        gate.set_drain_issue(issue)
        if issue and issue != logged:
            logger.warning("retaining_collector_hold reason=%s", issue)
        logged = issue
        stop.wait(interval)
