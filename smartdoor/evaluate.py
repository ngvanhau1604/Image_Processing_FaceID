"""Fit camera-specific thresholds and summarize independent, labelled trials."""

import argparse
import csv
import hashlib
import json
import math
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from .storage import ROOT, Store, audit, data_directory, now_ms
from .vision import PROFILE


def fit(samples):
    known = sum(expected is not None for expected, *_ in samples)
    if not 0 < known < len(samples):
        raise ValueError("Cần lượt độc lập của cả người đã đăng ký và người lạ")
    choices = []
    for threshold in (v / 100 for v in range(20, 96)):
        for margin in (v / 100 for v in range(2, 21, 2)):
            right = wrong = 0
            for expected, candidate, top, second in samples:
                if candidate is not None and top >= threshold and top - second >= margin:
                    right += candidate == expected
                    wrong += candidate != expected
            if right and not wrong:
                choices.append((right, threshold, margin))
    if not choices:
        raise ValueError("Chưa tìm được ngưỡng nhận đúng và không nhận nhầm trong tập hiệu chỉnh")
    return max(choices)


def calibrate(store, device, filename, apply):
    digest = hashlib.sha256(filename.read_bytes()).hexdigest()
    with filename.open(encoding="utf-8-sig", newline="") as stream:
        labels = list(csv.DictReader(stream))
    seen, samples = set(), []
    with store.transaction() as db:
        for label in labels:
            request = label["request"].strip()
            if not request or request in seen or not label["session"].strip():
                raise ValueError("Thiếu mã phiên hoặc mã yêu cầu bị trùng")
            seen.add(request)
            event = db.execute(
                "SELECT * FROM events WHERE device=? AND request=?", (device, request)
            ).fetchone()
            if not event or event["profile"] != PROFILE or event["score"] is None:
                raise ValueError(f"Lượt không có điểm nhận diện hợp lệ: {request}")
            code = label["expected_code"].strip()
            person = (
                None
                if code == "UNKNOWN"
                else db.execute("SELECT id FROM people WHERE code=?", (code,)).fetchone()
            )
            if code != "UNKNOWN" and person is None:
                raise ValueError("Mã người dùng không tồn tại")
            samples.append(
                (person[0] if person else None, event["candidate"], event["score"], event["runner_up"])
            )
        right, threshold, margin = fit(samples)
        report = dict(
            device=device,
            profile=PROFILE,
            threshold=threshold,
            margin=margin,
            samples=len(samples),
            known_correct=right,
            manifest_sha256=digest,
            calibration_sessions=sorted({r["session"] for r in labels}),
            time=now_ms(),
        )
        if apply:
            db.execute(
                "UPDATE devices SET threshold=?,margin=?,profile=?,calibration=? WHERE id=?",
                (threshold, margin, PROFILE, json.dumps(report), device),
            )
            audit(db, "local_operator", "calibrate", device)
    return report


def percentile(values, p):
    return sorted(values)[math.ceil(p * len(values)) - 1] if values else None


def record_bolt(row, counts, correct_grant, opening_times):
    """Only direct bench observations can establish movement of the bolt."""
    observed = row.get("bolt_opened", "").strip() or "unobserved"
    timing = row.get("open_ms", "").strip()
    if observed not in {"yes", "no", "unobserved"}:
        raise ValueError("Sai trạng thái quan sát chốt")
    if observed != "unobserved" and not row.get("evidence_ref", "").strip():
        raise ValueError("Thiếu mã minh chứng quan sát chốt")
    counts["bolt_" + observed] += 1
    if observed == "yes" and correct_grant:
        counts["correct_opens"] += 1
    if timing:
        elapsed = float(timing)
        if observed != "yes" or not math.isfinite(elapsed) or elapsed <= 0:
            raise ValueError("Thời gian mở cần số dương và quan sát chốt mở")
        if correct_grant:
            opening_times.append(elapsed)


def summarize(rows, *, bench=False):
    groups = defaultdict(Counter)
    latency, pulses, seen = [], [], set()
    opening_times = []
    visit_latency = []
    authorized_codes = set()
    for row in rows:
        if None in row or None in row.values():
            raise ValueError("Số cột trong dòng thử không khớp tiêu đề CSV")
        row = {key: value.strip() for key, value in row.items()}
        request = row["request"]
        if not request or request in seen:
            raise ValueError("Mã lượt thử bị thiếu hoặc trùng")
        seen.add(request)
        group = row["scenario"]
        if group not in {
            "authorized",
            "unknown",
            "no_permission",
            "revoked",
            "multiple",
            "empty",
            "print",
            "video",
            "fault",
            "cycle",
        }:
            raise ValueError("Sai tên kịch bản")
        result = row["result"]
        if result not in {"GRANTED", "DENIED", "ERROR", "TIMEOUT"} or row["pulse"] not in {
            "yes",
            "no",
            "unobserved",
        }:
            raise ValueError("Sai kết quả hoặc trạng thái quan sát")
        if not all(row[k] for k in ("session", "condition", "expected_code")):
            raise ValueError("Thiếu điều kiện hoặc nhãn thực nghiệm")
        counts = groups[group]
        counts["trials"] += 1
        counts[result] += 1
        counts["pulse_" + row["pulse"]] += 1
        if group == "authorized":
            if row["expected_code"].upper() == "UNKNOWN":
                raise ValueError("Lượt có quyền cần mã người đã đăng ký")
            authorized_codes.add(row["expected_code"])
        correct = (
            group == "authorized" and result == "GRANTED"
            and row["expected_code"] == row["recognized_code"]
        )
        if correct:
            counts["correct_identity_grants"] += 1
        if bench:
            record_bolt(row, counts, correct, opening_times)
        elif row.get("open_ms") or row.get("bolt_opened", "") not in {"", "unobserved"}:
            raise ValueError("Không dùng giả lập làm minh chứng chuyển động chốt")
        if result != "TIMEOUT":
            value = float(row["latency_ms"])
            if not math.isfinite(value) or value < 0:
                raise ValueError("Độ trễ không hợp lệ")
            latency.append(value)
        if row.get("auth_ms"):
            elapsed = float(row["auth_ms"])
            if not correct or not math.isfinite(elapsed) or elapsed <= 0:
                raise ValueError("auth_ms cần thời gian dương cho lượt xác thực đúng")
            visit_latency.append(elapsed)
        if row["pulse_ms"]:
            width = float(row["pulse_ms"])
            if not math.isfinite(width) or width < 0 or row["pulse"] != "yes":
                raise ValueError("Độ dài xung không hợp lệ")
            pulses.append(width)
            if width > 2000:
                counts["block_overrun"] += 1
            if width >= 5000:
                counts["ly03_pulse_limit_exceeded"] += 1
    for scenario, counts in groups.items():
        trials = counts["trials"]
        for result in ("GRANTED", "DENIED", "ERROR", "TIMEOUT"):
            counts[result.lower() + "_pct"] = round(100 * counts[result] / trials, 2)
        if scenario == "authorized":
            counts["correct_identity_grant_pct"] = round(100 * counts["correct_identity_grants"] / trials, 2)
            counts["wrong_identity_grant_pct"] = round(
                100 * (counts["GRANTED"] - counts["correct_identity_grants"]) / trials, 2
            )
    report = dict(
        trials=len(seen),
        distinct_authorized_codes=len(authorized_codes),
        by_scenario=groups,
        measured_latency=len(latency),
        latency_p50_ms=percentile(latency, 0.5),
        latency_p95_ms=percentile(latency, 0.95),
        measured_pulses=len(pulses),
        pulse_min_ms=min(pulses, default=None),
        pulse_max_ms=max(pulses, default=None),
    )
    positive, stranger = groups.get("authorized", Counter()), groups.get("unknown", Counter())

    def percentage(numerator, denominator):
        return round(100 * numerator / denominator, 2) if denominator else None

    report["authentication"] = dict(
        success_pct=percentage(positive["correct_identity_grants"], positive["trials"]),
        false_reject_pct=percentage(positive["DENIED"], positive["trials"]),
        false_accept_pct=percentage(stranger["GRANTED"], stranger["trials"]),
        measured_visits=len(visit_latency),
        visit_p50_ms=percentile(visit_latency, 0.5),
        visit_p95_ms=percentile(visit_latency, 0.95),
    )
    if bench:
        valid = groups.get("authorized", Counter())
        negative = Counter()
        for name in ("unknown", "no_permission", "revoked", "multiple", "empty"):
            negative.update(groups.get(name, {}))
        report["bench"] = dict(
            authorized_trials=valid["trials"],
            authorized_unobserved=valid["bolt_unobserved"],
            correct_opens=valid["correct_opens"],
            correct_open_pct=(
                round(100 * valid["correct_opens"] / valid["trials"], 2)
                if valid["trials"] and not valid["bolt_unobserved"] else None
            ),
            measured_correct_opens=len(opening_times),
            open_p50_ms=percentile(opening_times, 0.5),
            open_p95_ms=percentile(opening_times, 0.95),
            negative_trials=negative["trials"],
            negative_grants=negative["GRANTED"],
            negative_pulses=negative["pulse_yes"],
            negative_opens=negative["bolt_yes"],
            negative_unobserved=negative["bolt_unobserved"],
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="cmd", required=True)
    cal = subs.add_parser("calibrate")
    cal.add_argument("csv", type=Path)
    cal.add_argument("--device", required=True)
    cal.add_argument("--apply", action="store_true")
    test = subs.add_parser("report")
    test.add_argument("csv", type=Path)
    test.add_argument("--camera", required=True)
    test.add_argument("--device", required=True)
    test.add_argument("--evidence", choices=["simulator", "bench"], required=True)
    args = parser.parse_args()
    store = Store(data_directory())
    if args.cmd == "calibrate":
        report = calibrate(store, args.device, args.csv, args.apply)
    else:
        with args.csv.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            columns = reader.fieldnames or []
            required = {
                "request", "scenario", "session", "condition", "expected_code",
                "recognized_code", "result", "pulse", "pulse_ms", "latency_ms",
            }
            optional = {"bolt_opened", "open_ms", "evidence_ref", "auth_ms"}
            if not required <= set(columns) <= required | optional or len(columns) != len(set(columns)):
                parser.error("Kiểm tra tiêu đề CSV nghiệm thu, có cột thiếu, lạ hoặc trùng")
            rows = list(reader)
        if not rows:
            parser.error("Cần có lượt thử")
        with store.transaction(False) as db:
            device = db.execute(
                "SELECT calibration,simulated FROM devices WHERE id=?", (args.device,)
            ).fetchone()
        if not device or bool(device["simulated"]) != (args.evidence == "simulator"):
            parser.error("Loại bằng chứng không khớp thiết bị")
        calibration = json.loads(device["calibration"]) if device["calibration"] else {}
        try:
            report = summarize(rows, bench=args.evidence == "bench")
        except ValueError as exc:
            parser.error(str(exc))
        sessions = {r["session"].strip() for r in rows}
        if {s.strip() for s in calibration.get("calibration_sessions", [])} & sessions:
            parser.error("Phiên nghiệm thu trùng phiên hiệu chỉnh")
        report.update(
            camera=args.camera,
            device=args.device,
            evidence=args.evidence,
            model=PROFILE,
            calibration=calibration,
            conditions=sorted({r["condition"].strip() for r in rows}),
            sessions=sorted(sessions),
            git_commit=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
