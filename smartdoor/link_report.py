"""Bounded, aggregate-only correlation of Serial, ASGI and device events."""
from collections import Counter, defaultdict
from datetime import datetime
from math import ceil
import re

from .protocol import VERIFY

SERIAL = ("capture_ms", "frame_age_ms", "jpeg_q", "bytes", "connect_ms", "tx_ms", "worst_write_ms",
          "reply_ms", "latency_ms", "idle_ms", "planned_ms")
SERVER = ("body_ms", "stall_ms", "dispatch_ms", "lock_ms", "db_open_ms", "db_auth_ms", "ai_ms",
          "db_reopen_ms", "db_decision_ms", "send_ms", "total_ms")
REQUEST = re.compile(r"\brequest(?:=|': ')([0-9a-f]{32})\b")
NUMBER = re.compile(r"\b([a-z_]+)(?:=|': )(-?\d+(?:\.\d+)?)")


def tail(path, limit):
    if not path.is_file():
        return
    with path.open("rb") as source:
        source.seek(max(0, path.stat().st_size-limit))
        if source.tell():
            source.readline()
        for line in source:
            yield line.decode("utf8", "replace")


def percentiles(values):
    values = sorted(values)
    return [values[ceil(len(values)*p)-1] for p in (.5, .95)] if values else []


def report(root, rows, end):
    """Rows are (decision timestamp, boot, request) from a single device, in event order."""
    ids = {r[2] for r in rows}
    client = defaultdict(dict)
    server = {}
    counts = Counter()
    for line in tail(root/"serial.log", 8_000_000):
        try:
            at = int(datetime.fromisoformat(line.split(" ", 1)[0]).timestamp()*1000)
        except (ValueError, OverflowError, OSError):
            continue
        if not end-900_000 < at <= end:
            continue
        if "audio_start=offline" in line:
            counts["audio_offline"] += 1
        match = REQUEST.search(line)
        if match:
            values = {k: int(n) for k, n in NUMBER.findall(line) if "." not in n}
            if "path="+VERIFY in line and "status" in values:
                counts["status="+str(values["status"])] += 1
                if values.get("reused") == 0:
                    counts["new_tls_attempts"] += 1
            client[match[1]].update(values)
    for line in tail(root/"lan.log", 16_000_000):
        if "verify {" not in line:
            continue
        match = REQUEST.search(line)
        if match and match[1] in ids:
            server[match[1]] = {k: float(n) for k, n in NUMBER.findall(line)}
    completed = [v for v in client.values() if "capture_ms" in v and "status" in v]
    def stages(items, keys):
        return {k: percentiles(item[k] for item in items if k in item)
                for k in keys if any(k in item for item in items)}

    gaps = sorted((b[0]-a[0], b[2]) for a, b in zip(rows, rows[1:]) if a[1] == b[1] and b[0] >= a[0])
    out = {
        "window": dict(events=len(ids), matched_trace=len(server), serial_attempts=len(completed),
                       serial_matched_events=len(ids.intersection(client)), **counts),
        "esp_p50_p95": stages(completed, SERIAL),
        "backend_p50_p95": stages(server.values(), SERVER),
    }
    if gaps:
        gap, key = gaps[ceil(.95*len(gaps))-1]
        merged = {**client.get(key, {}), **server.get(key, {})}
        out["p95_gap_final_request"] = {"gap_ms": gap, **{k: merged[k] for k in SERIAL+SERVER if k in merged}}
    return out
