"""Replay private capture sessions against the production YuNet/SFace pipeline."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import time

import numpy as np
import psutil
import cv2
import subprocess

from ai_pipeline.gallery import CompiledGallery
from .evaluate import percentile
from .access import CONFIRM_WINDOW_MS
from .storage import ROOT, data_directory
from .vision import DETECT_MAX_SIDE, PROFILE, Vision


def measure(root, vision, split, threshold, margin, confirmations, templates):
    sessions = []
    seen = set()
    gallery = defaultdict(list)
    reasons, counts = Counter(), Counter()
    delays = defaultdict(list)
    process = psutil.Process()
    peak_sampled_rss = process.memory_info().rss
    failures = []
    for meta in sorted(root.glob("*/session.json")):
        labels = json.loads(meta.read_text(encoding="utf8"))
        if labels["session"] != meta.parent.name:
            raise ValueError("Session metadata mismatch")
        if labels["split"] in ("enroll", split):
            sessions.append((labels, meta.parent))
    # Compare only fingerprints across splits; keep held-out scores unseen.
    owners = {}
    for manifest in root.glob("*/frames.jsonl"):
        for line in manifest.read_text(encoding="utf8").splitlines():
            digest = json.loads(line)["sha256"]
            if digest in owners:
                raise ValueError(
                    f"Duplicate JPEG in {owners[digest]} and {manifest.parent.name}"
                )
            owners[digest] = manifest.parent.name

    def frames(folder):
        items = (folder / "frames.jsonl").read_text(encoding="utf8").splitlines()
        for item in sorted(map(json.loads, items), key=lambda r: r["timestamp_ns"]):
            digest = item["sha256"]
            name = f"{int(item['timestamp_ns'])}-{digest}.jpg"
            if (
                item["file"] != name
                or len(digest) != 64
                or not all(c in "0123456789abcdef" for c in digest)
            ):
                raise ValueError("Invalid frame manifest")
            jpeg = (folder / name).read_bytes()
            if hashlib.sha256(jpeg).hexdigest() != digest or digest in seen:
                raise ValueError("Duplicate or changed JPEG: " + name)
            seen.add(digest)
            yield item, jpeg

    for labels, folder in sessions:
        if labels["split"] != "enroll":
            continue
        if labels["role"] not in ("authorized", "revoked"):
            raise ValueError("Unknown person in enrollment")
        vectors = gallery[labels["person"]]
        for _, raw in frames(folder):
            if len(vectors) < templates:
                obs = vision.observe(raw, enrolling=True)
                if obs.vector:
                    vectors.append(np.frombuffer(obs.vector, "<f4"))
    if not gallery or any(not g for g in gallery.values()):
        raise ValueError("Cần mẫu đăng ký đạt chất lượng cho mỗi người")
    compiled = CompiledGallery(gallery, 128, metric="cosine")
    for labels, folder in sessions:
        if labels["split"] != split:
            continue
        person, role = labels["person"], labels["role"]
        known = role in ("authorized", "revoked")
        if known != (person in gallery):
            raise ValueError("Role and enrollment disagree: " + folder.name)
        # Each visit has one authorized subject or none. Other known people may
        # have access; derive the complete ACL from enrollment metadata below.
        allowed = {
            s["person"]
            for s, _ in sessions
            if s["split"] == "enroll" and s["role"] == "authorized"
        }
        if role == "revoked":
            allowed.discard(person)
        elif role == "authorized":
            allowed.add(person)
        first = previous_time = candidate = confirmed = granted_person = None
        streak = 0
        for item, raw in frames(folder):
            stamp = item["timestamp_ns"]
            if first is None:
                first = stamp
            start = time.perf_counter()
            obs = vision.observe(raw, delays)
            after_ai = time.perf_counter()
            result = None
            if obs.vector:
                rank = compiled.match_many(
                    [np.frombuffer(obs.vector, "<f4")],
                    threshold=threshold,
                    margin=margin,
                )[0]
                result = rank.person_id
            peak_sampled_rss = max(peak_sampled_rss, process.memory_info().rss)
            reasons[obs.reason] += 1
            counts["frames"] += 1
            counts["single_subject_frames"] += known or role == "unknown"
            if known or role == "unknown":
                counts["detected_frames"] += obs.reason not in (
                    "no_face",
                    "invalid_jpeg",
                    "ai_unavailable",
                )
            counts["quality_rejected"] += obs.reason in (
                "small",
                "dark",
                "overexposed",
                "blurry",
                "low_detail",
            )
            end = time.perf_counter()
            delays["observe_ms"].append((after_ai - start) * 1000)
            delays["match_ms"].append((end - after_ai) * 1000)
            delays["receive_ms"].append(item["receive_ms"])
            if (
                result is not None
                and result == candidate
                and 0 <= stamp - previous_time <= CONFIRM_WINDOW_MS * 1_000_000
            ):
                streak += 1
            else:
                streak = int(result is not None)
            candidate, previous_time = result, stamp
            if confirmed is None and streak >= confirmations:
                confirmed = candidate
                delays["capture_to_confirmation_ms"].append((stamp - first) / 1e6)
            if (
                granted_person is None
                and streak >= confirmations
                and candidate in allowed
            ):
                granted_person = candidate
        if first is None:
            raise ValueError("Empty visit: " + folder.name)
        counts["visits"] += 1
        counts["known"] += known
        counts["unknown"] += role == "unknown"
        counts["authorized"] += role == "authorized"
        counts["correct_id"] += known and confirmed == person
        counts["wrong_id"] += known and confirmed is not None and confirmed != person
        counts["false_accept"] += role == "unknown" and confirmed is not None
        counts["false_reject"] += known and confirmed != person
        grant = granted_person is not None
        correct_grant = role == "authorized" and granted_person == person
        counts["correct_grant"] += correct_grant
        counts["wrong_grant"] += grant and not correct_grant
        if (
            (known and confirmed != person)
            or (not known and confirmed is not None)
            or grant != (role == "authorized")
        ):
            failures.append(folder.name)
    if not counts["visits"]:
        raise ValueError("Không có phiên " + split)

    def rate(n, d):
        return counts[n] / counts[d] if counts[d] else None

    return dict(
        evidence="offline_replay",
        profile=PROFILE,
        split=split,
        threshold=threshold,
        margin=margin,
        confirmations=confirmations,
        enrollment_limit=templates,
        counts=dict(counts),
        reasons=dict(reasons),
        FAR=rate("false_accept", "unknown"),
        FRR=rate("false_reject", "known"),
        correct_id_rate=rate("correct_id", "known"),
        wrong_id_rate=rate("wrong_id", "known"),
        detection_rate=rate("detected_frames", "single_subject_frames"),
        quality_reject_rate=rate("quality_rejected", "frames"),
        correct_grant_rate=rate("correct_grant", "authorized"),
        latency={
            k: dict(p50=percentile(v, 0.5), p95=percentile(v, 0.95))
            for k, v in delays.items()
        },
        sampled_peak_rss_mib=peak_sampled_rss / 2**20,
        failed_sessions=failures,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--split", choices=["cal", "test"], default="cal")
    p.add_argument("--threshold", type=float, default=0.45)
    p.add_argument("--margin", type=float, default=0.06)
    p.add_argument("--confirmations", type=int, choices=range(1, 6), default=2)
    p.add_argument("--templates", type=int, choices=range(1, 11), default=5)
    p.add_argument("--max-side", type=int, default=DETECT_MAX_SIDE)
    p.add_argument("--detector-threshold", type=float, default=0.9)
    p.add_argument(
        "--min-face", type=int, choices=range(80, 257), default=80, metavar="80..256"
    )
    p.add_argument("--preprocess", choices=["original", "clahe"], default="original")
    p.add_argument("--alignment", choices=["landmarks", "crop"], default="landmarks")
    args = p.parse_args()
    if not 0 <= args.threshold <= 1 or not 0 <= args.margin <= 1:
        p.error("Invalid threshold or margin")
    home = data_directory()
    vision = Vision(
        home / "models",
        max_side=args.max_side,
        score_threshold=args.detector_threshold,
        min_face=args.min_face,
        preprocess=args.preprocess,
        alignment=args.alignment,
    )
    vision.load()
    cpu = time.process_time()
    start = time.perf_counter()
    report = measure(
        home / "captures",
        vision,
        args.split,
        args.threshold,
        args.margin,
        args.confirmations,
        args.templates,
    )
    digest = hashlib.sha256()
    for path in sorted((home / "captures").glob("*/*")):
        if path.name in ("session.json", "frames.jsonl"):
            digest.update(path.relative_to(home).as_posix().encode())
            digest.update(path.read_bytes())
    report.update(
        dataset_sha256=digest.hexdigest(),
        opencv=cv2.__version__,
        commit=subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, encoding="utf-8"
        ).strip(),
        min_face=args.min_face,
        alignment=args.alignment,
        preprocess=args.preprocess,
        detector_threshold=args.detector_threshold,
        max_side=args.max_side,
        cpu_seconds=time.process_time() - cpu,
        wall_seconds=time.perf_counter() - start,
    )
    out = home / f"replay-{args.split}-{time.time_ns()}.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf8")
    from .replay_report import comparison

    comparison(home)
    print(out)


if __name__ == "__main__":
    main()
