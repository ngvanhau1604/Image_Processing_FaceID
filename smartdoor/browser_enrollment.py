"""Browser-camera enrollment checked on the collecting camera itself.

Collect on phone/laptop web camera; the system then checks quality, compares
an existing person with their old samples plus door-history evidence, and a
passing sample is activated and granted door permission immediately. The
person does not travel to the door for a confirmation test. Web camera never
authenticates/unlocks: the ESP32 door remains the sole verifier, and the
first real door visit either opens normally or starts the recollect cycle
(after the third failed phone cycle, ESP32 enrollment is mandatory).
Pending vectors live outside templates, so gallery revision/calibration/
weights do not change before activation.
"""

import hashlib
import json
import logging
import secrets
from io import BytesIO
import cv2
import numpy as np
from fastapi import Depends, HTTPException, Request
from PIL import Image
from pydantic import BaseModel, Field
from ai_pipeline.gallery import CompiledGallery
from .admin import change, cookie_digest, current_admin, router
from .enrollment import (
    BINS,
    _archive_excess,
    _gallery_separation_ok,
    _preserve_calibration,
    auto_recover_calibration,
    pose_bin,
    unit_vector,
)
from .storage import audit, now_ms
from .vision import PROFILE, Vision, calibration_state, revision, session_weights

COLLECT_MS = 180_000
TEST_MS = 120_000
PENDING_MS = 86_400_000
APPROVED_MS = 600_000
MAX_BODY = 512_000
MAX_SIDE = 960
MAX_PIXELS = 1_000_000
SHADOW_WARMUP = 5  # entry frames discarded: pose/distance not yet stable
SHADOW_TARGET = 20  # scored frames before a fail conclusion
SHADOW_MIN = 10
ACTIVATED_MS = 600_000  # activated status row kept briefly for the web UI
AUTO_CYCLES = 3  # back-to-back automatic test windows after collection
MAX_CYCLES = 6  # manual diagnostic shadow retests are bounded
PHONE_MAX_ATTEMPTS = 3
BROWSER_LABELS = {"kinh", "khong-kinh"}
GUIDED_BINS = ("frontal", "turn_left", "turn_right")
# Shadow-only stricter self-check (Đợt 4D): measured and shown, never blocks
# activation until enough real sessions prove it does not reject good ones.
SHADOW_CONSISTENCY_MEDIAN = 0.70
SHADOW_CONSISTENCY_P25 = 0.60


def final_quotas(target):
    """Frontal-majority final set: the door mostly sees a straight face."""
    frontal = max(3, (target * 3 + 4) // 5)  # ceil(60%)
    rest = max(0, target - frontal)
    return {"frontal": frontal, "turn_left": (rest + 1) // 2,
            "turn_right": rest // 2}


def candidate_quotas(target, mode="guided"):
    if mode != "guided":
        return {}
    return {bin_: quota * 2 for bin_, quota in final_quotas(target).items()}


def candidate_target(target, mode="guided"):
    quotas = candidate_quotas(target, mode)
    return sum(quotas.values()) if quotas else target * 2

DOOR_FAILURE_FRAMES = 10  # valid single-face frames below threshold = one failed visit
DOOR_FAILURE_GAP_MS = 15_000
log = logging.getLogger(__name__)


class BrowserEnrollment(BaseModel):
    person: int
    device: str
    samples: int = Field(default=10, ge=5, le=10)
    label: str = "khong-kinh"
    mode: str = "guided"


def normalized_domain_jpeg(body):
    """Shadow-only web->door domain normalization.

    Resize toward ESP32 VGA, mild gray-world white balance and luminance
    gamma, then JPEG recompression. The resulting vector is measured in
    _self_check but never inserted into templates in Đợt 4E, so it cannot
    open the door or widen an identity cluster.
    """
    frame = cv2.imdecode(np.frombuffer(body, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        return None, None
    height, width = frame.shape[:2]
    scale = min(1.0, 640 / max(width, height))
    if scale < 1.0:
        frame = cv2.resize(frame, (round(width * scale), round(height * scale)),
                           interpolation=cv2.INTER_AREA)
    means = frame.reshape(-1, 3).mean(axis=0)
    target = float(means.mean()) or 1.0
    gains = np.clip(target / np.maximum(means, 1.0), 0.8, 1.25)
    frame = np.clip(frame.astype(np.float32) * gains, 0, 255)
    luminance = float(cv2.cvtColor(frame.astype(np.uint8), cv2.COLOR_BGR2GRAY).mean())
    gamma = float(np.clip(np.log(120 / 255) / np.log(max(luminance, 1.0) / 255)
                          if 1 < luminance < 254 else 1.0, 0.75, 1.35))
    frame = np.clip(255 * (frame / 255) ** gamma, 0, 255).astype(np.uint8)
    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
    if not ok:
        return None, None
    data = encoded.tobytes()
    return data, {"width": int(frame.shape[1]), "height": int(frame.shape[0]),
                  "jpeg_bytes": len(data), "jpeg_quality": 75,
                  "gamma": round(gamma, 4),
                  "white_balance_gains": [round(float(x), 4) for x in gains]}


def _hash(v):
    return hashlib.sha256(v.encode()).hexdigest()


def _origin(request):
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Nguồn yêu cầu không hợp lệ")


def cleanup(db, now=None):
    now = now or now_ms()
    db.execute("DELETE FROM browser_enrollments WHERE expires<=?", (now,))
    for r in db.execute(
        "SELECT id,test_stats FROM pending_enrollments WHERE state='testing' AND test_expires<=?",
        (now,),
    ).fetchall():
        stats = json.loads(r[1] or "{}")
        stats["conclusion"] = "timeout"
        db.execute(
            "UPDATE pending_enrollments SET state='pending',test_expires=NULL,test_stats=? WHERE id=?",
            (json.dumps(stats), r[0]),
        )
    # Approved rows are retried by maybe_progress_auto/shadow_score until the
    # pending row itself expires; do not silently drop a passing conclusion.
    db.execute("DELETE FROM pending_enrollments WHERE expires<=?", (now,))


def _pause(db, device):
    r = db.execute(
        "SELECT pause_mode,pause_until FROM devices WHERE id=?", (device,)
    ).fetchone()
    if r and r[0] and (r[1] is None or r[1] > now_ms()):
        return r[0]
    return None


class _Blocked(Exception):
    """Activation cannot be applied yet; sample stays out of the gallery."""

    def __init__(self, code, message, transient=False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.transient = transient


def _stats(row):
    try:
        stats = json.loads(row["test_stats"] or "{}")
    except (TypeError, ValueError):
        stats = {}
    return stats if isinstance(stats, dict) else {}


def _fresh_stats(cycle, auto=True):
    return {
        "scores": [],
        "margins": [],
        "passes": 0,
        "consecutive": 0,
        "max_consecutive": 0,
        "skipped": 0,
        "other_skipped": 0,
        "warmup": SHADOW_WARMUP,
        "target": SHADOW_TARGET,
        "conclusion": None,
        "auto": auto,
        "cycle": cycle,
    }


def _allowed(db, person, device):
    return bool(
        db.execute(
            "SELECT 1 FROM permissions WHERE person=? AND device=?",
            (person, device),
        ).fetchone()
    )


def _cycle(db, person):
    return db.execute(
        "SELECT * FROM phone_enrollment_cycles WHERE person=?", (person,)
    ).fetchone()


def cycle_dict(db, person):
    row = _cycle(db, person)
    if not row:
        return {"person": person, "attempt_count": 0, "awaiting_session": None,
                "awaiting_since": None, "must_use_esp32": False,
                "failure_frames": 0, "last_failure_at": None, "last_failure": None}
    out = dict(row)
    out["must_use_esp32"] = bool(out["must_use_esp32"])
    try:
        out["last_failure"] = json.loads(out["last_failure"]) if out["last_failure"] else None
    except (TypeError, ValueError):
        out["last_failure"] = None
    out.pop("failure_scores", None)
    out.pop("ambiguous_scores", None)
    return out


def _ensure_cycle(db, person, device):
    db.execute(
        "INSERT OR IGNORE INTO phone_enrollment_cycles(person,device,updated_at) VALUES(?,?,?)",
        (person, device, now_ms()),
    )
    return _cycle(db, person)


def _self_check(db, row):
    """Three-layer check on the collecting camera's own samples.

    Layer 1 quality (everyone), layer 2 comparison with the person's old
    active samples (existing people), layer 3 door-history evidence (recorded,
    never a face comparison: history stores no vectors). Returns
    (passed, stats) with concrete reasons; thresholds are the existing
    enrollment thresholds, never loosened here.
    """
    templates = db.execute(
        "SELECT vector,bin,quality,diagnostics,alt_vector,alt_diagnostics "
        "FROM pending_templates WHERE pending=? ORDER BY id",
        (row["id"],),
    ).fetchall()
    vectors = [unit_vector(t["vector"]) for t in templates]
    bins = sorted({t["bin"] for t in templates if t["bin"] in BINS})
    reasons = []
    if len(vectors) < 5 or any(v is None for v in vectors):
        reasons.append("Mẫu chưa đủ hoặc không đọc được, hãy thu lại")
        vectors = [v for v in vectors if v is not None]
    bin_counts_early = {}
    for t in templates:
        if t["bin"]:
            bin_counts_early[t["bin"]] = bin_counts_early.get(t["bin"], 0) + 1
    if row["mode"] == "guided" and not (
        bin_counts_early.get("frontal", 0) * 2 >= len(templates)
        and bin_counts_early.get("turn_left", 0) >= 1
        and bin_counts_early.get("turn_right", 0) >= 1
        and not (set(bins) - set(GUIDED_BINS))
    ):
        reasons.append(
            "Chưa đúng bộ góc mặt thẳng chiếm đa số "
            "(cần ít nhất nửa số mẫu chính diện, quay nhẹ trái và phải)")
    pair = [float(vectors[i] @ vectors[j])
            for i in range(len(vectors)) for j in range(i + 1, len(vectors))]
    consistency = round(float(np.median(pair)), 4) if pair else None
    if pair and (consistency < 0.45 or max(pair) >= 0.995):
        reasons.append("Các mẫu trong phiên chưa nhất quán hoặc trùng nhau, hãy thu lại")
    qualities = [float(t["quality"] or 0) for t in templates]
    bin_counts = {}
    for t in templates:
        if t["bin"]:
            bin_counts[t["bin"]] = bin_counts.get(t["bin"], 0) + 1
    diag_rows = []
    for t in templates:
        try:
            value = json.loads(t["diagnostics"] or "{}")
        except (TypeError, ValueError):
            value = {}
        if isinstance(value, dict):
            diag_rows.append(value)
    def diag_median(path):
        values = []
        for item in diag_rows:
            cur = item
            for key in path:
                cur = cur.get(key) if isinstance(cur, dict) else None
            if isinstance(cur, (int, float)):
                values.append(float(cur))
        return round(float(np.median(values)), 4) if values else None
    # Layer 2: old active samples of this person vs everyone else.
    own, other, own_sources = [], [], set()
    for t in db.execute(
        "SELECT t.person,t.vector,s.source FROM templates t "
        "LEFT JOIN enrollment_sessions s ON s.id=t.session "
        "WHERE t.profile=? AND (t.session IS NULL OR s.active=1)",
        (PROFILE,),
    ):
        v = unit_vector(t["vector"])
        if v is None:
            continue
        if t["person"] == row["person"]:
            own.append(v)
            if t["source"]:
                own_sources.add(t["source"])
        else:
            other.append(v)
    own_median = other_max = margin_median = None
    if own and vectors:
        own_scores, margins = [], []
        for v in vectors:
            own_best = max(float(v @ o) for o in own)
            other_best = max((float(v @ o) for o in other), default=-1.0)
            own_scores.append(own_best)
            margins.append(own_best - other_best)
            other_max = other_best if other_max is None else max(other_max, other_best)
        own_median = round(float(np.median(own_scores)), 4)
        margin_median = round(float(np.median(margins)), 4)
        if own_median < 0.45:
            reasons.append("Mẫu mới chưa khớp mẫu cũ của người này, hãy thu lại")
        if margin_median < 0.06:
            reasons.append("Mẫu mới quá gần người khác, hãy thu lại")
        if other_max is not None and other_max >= 0.60:
            reasons.append("Mẫu mới giống người khác, kiểm tra lại người được thu")
    elif other and vectors:
        other_max = round(max(float(v @ o) for v in vectors for o in other), 4)
        if other_max >= 0.60:
            reasons.append("Mẫu mới giống người đã có trong hệ thống, kiểm tra lại người được thu")
    # Layer 3: history evidence only (no vectors are stored in events).
    grants = db.execute(
        "SELECT score,time FROM events WHERE decision='GRANTED' AND reason<>'manual' "
        "AND (person=? OR person_history_id=?) ORDER BY id DESC LIMIT 50",
        (row["person"], row["person"]),
    ).fetchall()
    grant_scores = [float(g[0]) for g in grants if g[0] is not None]
    # Đợt 4E domain-normalization shadow: alternate vectors are measured
    # against the same old/other galleries but never activated.
    alt_vectors = [unit_vector(t["alt_vector"]) if t["alt_vector"] else None
                   for t in templates]
    alt_pairs = [float(alt_vectors[i] @ alt_vectors[j])
                 for i in range(len(alt_vectors)) if alt_vectors[i] is not None
                 for j in range(i + 1, len(alt_vectors)) if alt_vectors[j] is not None]
    same_scores = [float(v @ a) for v, a in zip(vectors, alt_vectors) if a is not None]
    alt_own = alt_other = alt_margin = None
    usable_alt = [a for a in alt_vectors if a is not None]
    if usable_alt and (own or other):
        own_scores = [max((float(a @ o) for o in own), default=None) for a in usable_alt]
        other_scores = [max((float(a @ o) for o in other), default=None) for a in usable_alt]
        if own:
            alt_own = round(float(np.median(own_scores)), 4)
        if other:
            alt_other = round(float(max(other_scores)), 4)
        if own and other:
            alt_margin = round(float(np.median(
                [a - b for a, b in zip(own_scores, other_scores)])), 4)
    alt_consistency = round(float(np.median(alt_pairs)), 4) if alt_pairs else None
    if len(usable_alt) < 5:
        domain_recommendation = "insufficient_data"
    elif (alt_other is not None and alt_other >= 0.60) or (
            alt_margin is not None and alt_margin < 0.06):
        domain_recommendation = "unsafe_separation"
    elif own and alt_own is not None and own_median is not None and (
            alt_own > own_median + 0.02
            and (alt_consistency or 0) >= (consistency or 0) - 0.02):
        domain_recommendation = "promising"
    elif not own and alt_consistency is not None and consistency is not None and (
            alt_consistency > consistency + 0.02):
        domain_recommendation = "promising"
    else:
        domain_recommendation = "not_promising"
    domain_shadow = {
        "mode": "shadow", "applied": False, "samples": len(usable_alt),
        "consistency_median": alt_consistency,
        "same_sample_median": round(float(np.median(same_scores)), 4) if same_scores else None,
        "own_median": alt_own, "other_max": alt_other,
        "margin_median": alt_margin, "recommendation": domain_recommendation,
        "note": "Mẫu chuẩn hóa miền chỉ chạy bóng, chưa đưa vào thư viện mở cửa.",
    }
    stats = {
        "check": "same_camera",
        "domain_shadow": domain_shadow,
        "quality": {"samples": len(templates), "bins": bins,
                    "bin_counts": bin_counts,
                    "frontal_ratio": round(bin_counts.get("frontal", 0) / len(templates), 4) if templates else None,
                    "consistency_median": consistency,
                    "consistency_p25": round(float(np.percentile(pair, 25)), 4) if pair else None,
                    "consistency_p10": round(float(np.percentile(pair, 10)), 4) if pair else None,
                    "consistency_min": round(float(min(pair)), 4) if pair else None,
                    # Historical field name: this is YuNet detector confidence,
                    # not measured brightness/sharpness. Keep it for old rows
                    # and expose the honest name beside it.
                    "quality_median": round(float(np.median(qualities)), 4) if qualities else None,
                    "detector_score_median": diag_median(("detector_score",)) or (
                        round(float(np.median(qualities)), 4) if qualities else None),
                    "face_side_median": diag_median(("face_side",)),
                    "face_ratio_median": diag_median(("face_ratio",)),
                    "brightness_median": diag_median(("quality", "brightness")),
                    "contrast_median": diag_median(("quality", "contrast")),
                    "sharpness_median": diag_median(("quality", "laplacian_variance")),
                    "measured_quality_median": diag_median(("quality_score",))},
        "old_samples": {"exists": bool(own), "sources": sorted(own_sources),
                        "own_median": own_median, "other_max": other_max,
                        "margin_median": margin_median,
                        "cross_camera": "door_camera" in own_sources,
                        # Same person, but the new samples sit in a different
                        # appearance cluster (e.g. glasses vs no glasses):
                        # identity is proven (>=0.45, clear margin) yet the
                        # cross-state match is below the door threshold.
                        # Both sessions must stay active; neither state may
                        # be treated as replacing the other.
                        "supplementary_cluster": bool(
                            own and own_median is not None
                            and 0.45 <= own_median < 0.72),
                        "supplementary_warning": (
                            "Mẫu mới là trạng thái ngoại hình bổ sung (ví dụ "
                            "đeo/tháo kính): khớp mẫu cũ dưới ngưỡng mở cửa "
                            "nhưng vẫn đủ chứng minh cùng người. Giữ cả hai "
                            "phiên đang dùng và kiểm tra lại trạng thái cũ "
                            "tại cửa sau khi áp dụng."
                            if own and own_median is not None
                            and 0.45 <= own_median < 0.72 else None)},
        "history": {"grants": len(grants),
                    "grant_score_median": round(float(np.median(grant_scores)), 4) if grant_scores else None,
                    "last_grant_at": grants[0][1] if grants else None},
        "reasons": reasons,
    }
    shadow_reasons = []
    if consistency is not None and consistency < SHADOW_CONSISTENCY_MEDIAN:
        shadow_reasons.append(
            f"Nhất quán trung vị {consistency} dưới mốc bóng "
            f"{SHADOW_CONSISTENCY_MEDIAN}")
    p25 = stats["quality"]["consistency_p25"]
    if p25 is not None and p25 < SHADOW_CONSISTENCY_P25:
        shadow_reasons.append(
            f"Nhất quán mốc 25% {p25} dưới mốc bóng {SHADOW_CONSISTENCY_P25}")
    if (stats["quality"]["frontal_ratio"] or 0) < 0.5:
        shadow_reasons.append("Mẫu chính diện chưa chiếm đa số")
    measured = stats["quality"]["measured_quality_median"]
    if measured is not None and measured < 0.35:
        shadow_reasons.append("Chất lượng sáng/nét đo được còn thấp")
    face_ratio = stats["quality"]["face_ratio_median"]
    if face_ratio is not None and not 0.18 <= face_ratio <= 0.52:
        shadow_reasons.append("Kích thước mặt chưa trong khoảng chuẩn thu web")
    stats["shadow_self_check"] = {
        "mode": "shadow", "passed": not shadow_reasons,
        "reasons": shadow_reasons,
        "thresholds": {"consistency_median": SHADOW_CONSISTENCY_MEDIAN,
                       "consistency_p25": SHADOW_CONSISTENCY_P25,
                       "frontal_ratio": 0.5},
        "note": "Tiêu chí chặt đang chạy bóng: chỉ cảnh báo, chưa chặn áp dụng.",
    }
    return not reasons, stats


def _fail_cycle(db, row, scores, threshold, actor="system", source="door"):
    """Count one failed phone cycle; third failure locks phone enrollment."""
    person = row["person"]
    attempt = int(row["attempt_count"] or 1)
    must = 1 if attempt >= PHONE_MAX_ATTEMPTS else 0
    now = now_ms()
    failure = {"attempt": attempt, "frames": len(scores),
               "best": max(scores), "median": round(float(np.median(scores)), 4),
               "threshold": threshold, "must_use_esp32": bool(must), "source": source}
    db.execute(
        "UPDATE phone_enrollment_cycles SET awaiting_session=NULL,awaiting_since=NULL,"
        "must_use_esp32=?,failure_frames=0,failure_scores='[]',ambiguous_frames=0,"
        "ambiguous_scores='[]',last_failure_at=?,last_failure=?,updated_at=? WHERE person=?",
        (must, now, json.dumps(failure), now, person),
    )
    if row["awaiting_session"]:
        db.execute(
            "UPDATE enrollment_sessions SET health='weak',health_reason=?,health_at=? WHERE id=?",
            (json.dumps(failure), now, row["awaiting_session"]),
        )
    audit(db, actor, "phone_enrollment_door_failed",
          f"{person}/attempt:{attempt}/best:{failure['best']}/must_esp32:{must}/{source}")
    return failure


def track_door_attempt(db, device, obs, result, faces, session, disabled=False):
    """Confirm or fail the awaiting phone cycle from one real door frame.

    Success (grant, or recognized at/above threshold but held only by
    pause-unlock/cooldown/confirm) resets the cycle. Failure needs
    DOOR_FAILURE_FRAMES valid single-face frames whose nearest candidate is
    this person, clearly ahead of the runner-up, yet below the door
    threshold: a stranger/ambiguous/technical frame never counts against
    anyone. Returns True when cycle state changed.
    """
    try:
        if session or disabled or obs.count != 1 or obs.vector is None:
            return False
        rows = db.execute(
            "SELECT * FROM phone_enrollment_cycles WHERE device=? AND awaiting_session IS NOT NULL",
            (device["id"],),
        ).fetchall()
        if not rows:
            return False
        threshold = max(0.72, device["threshold"] or 0.72)
        margin = device["margin"] or 0.06
        changed = False
        for row in rows:
            person = row["person"]
            recognized = (
                (result.status == "GRANTED" and result.person == person)
                or (result.person == person and result.reason in
                    ("confirm_face", "cooldown", "paused_unlock", "permission_denied",
                     "liveness_retry", "pulse_active")
                    and (result.score or 0) >= threshold)
            )
            if recognized:
                if row["awaiting_session"]:
                    db.execute(
                        "UPDATE enrollment_sessions SET health='door_confirmed',"
                        "health_reason=?,health_at=? WHERE id=?",
                        (json.dumps({"score": result.score, "threshold": threshold}),
                         now_ms(), row["awaiting_session"]),
                    )
                db.execute(
                    "UPDATE phone_enrollment_cycles SET attempt_count=0,awaiting_session=NULL,"
                    "awaiting_since=NULL,must_use_esp32=0,failure_frames=0,failure_scores='[]',"
                    "ambiguous_frames=0,ambiguous_scores='[]',"
                    "last_failure=NULL,last_failure_at=NULL,updated_at=? WHERE person=?",
                    (now_ms(), person),
                )
                audit(db, "system", "phone_enrollment_door_confirmed",
                      f"{person}/attempt:{row['attempt_count']}")
                changed = True
                continue
            candidate = getattr(result, "candidate", None)
            score, runner = result.score, result.runner_up
            valid_failure = (
                candidate == person and score is not None and score < threshold
                and runner is not None and score - runner >= margin
                and result.reason in ("unknown", "no_authorized")
                and len(faces) == 1 and faces[0].reason == "unknown"
            )
            now = now_ms()
            if valid_failure:
                scores = json.loads(row["failure_scores"] or "[]")
                if row["updated_at"] and now - row["updated_at"] > DOOR_FAILURE_GAP_MS and scores:
                    scores = []  # a new visit, not one long stand
                scores.append(round(float(score), 4))
                if len(scores) < DOOR_FAILURE_FRAMES:
                    db.execute(
                        "UPDATE phone_enrollment_cycles SET failure_frames=?,failure_scores=?,updated_at=? WHERE person=?",
                        (len(scores), json.dumps(scores), now, person),
                    )
                    continue
                _fail_cycle(db, row, scores, threshold)
                changed = True
                continue
            # Ambiguous visit: one unknown face that is not provably this
            # person (nearest candidate is someone else, or the margin is
            # too small). Never auto-counted; after enough frames an admin
            # alert asks "was this person X?" and only confirmation counts.
            ambiguous = (
                score is not None
                and result.reason in ("unknown", "no_authorized")
                and len(faces) == 1 and faces[0].reason == "unknown"
            )
            if not ambiguous:
                continue
            scores = json.loads(row["ambiguous_scores"] or "[]")
            if row["updated_at"] and now - row["updated_at"] > DOOR_FAILURE_GAP_MS and scores:
                scores = []
            scores.append(round(float(score), 4))
            if len(scores) < DOOR_FAILURE_FRAMES:
                db.execute(
                    "UPDATE phone_enrollment_cycles SET ambiguous_frames=?,ambiguous_scores=?,updated_at=? WHERE person=?",
                    (len(scores), json.dumps(scores), now, person),
                )
                continue
            cur = db.execute(
                "INSERT OR IGNORE INTO ambiguous_visits(person,device,awaiting_session,created_at,frames,scores,candidate) "
                "VALUES(?,?,?,?,?,?,?)",
                (person, device["id"], row["awaiting_session"], now, len(scores),
                 json.dumps(scores), candidate),
            )
            db.execute(
                "UPDATE phone_enrollment_cycles SET ambiguous_frames=0,ambiguous_scores='[]',updated_at=? WHERE person=?",
                (now, person),
            )
            if cur.rowcount:
                audit(db, "system", "ambiguous_visit_alert",
                      f"{person}/session:{row['awaiting_session']}/best:{max(scores)}")
                changed = True
        return changed
    except Exception:
        log.exception("phone enrollment cycle tracking failed for %s", device["id"])
        return False


def reset_phone_cycle(db, person, device=None):
    """ESP32 enrollment (or admin reset) clears the phone cycle."""
    db.execute(
        "UPDATE phone_enrollment_cycles SET attempt_count=0,awaiting_session=NULL,"
        "awaiting_since=NULL,must_use_esp32=0,failure_frames=0,failure_scores='[]',"
        "ambiguous_frames=0,ambiguous_scores='[]',"
        "last_failure=NULL,last_failure_at=NULL,updated_at=? WHERE person=?",
        (now_ms(), person),
    )
    db.execute("DELETE FROM ambiguous_visits WHERE person=? AND state='pending'", (person,))


def _arm_block(db, row):
    """Why an automatic shadow test cannot start now, or None."""
    device = db.execute(
        "SELECT simulated FROM devices WHERE id=?", (row["device"],)
    ).fetchone()
    if not device or device[0]:
        return "device_unavailable"
    person = db.execute(
        "SELECT consent FROM people WHERE id=?", (row["person"],)
    ).fetchone()
    if not person or not person[0]:
        return "consent_missing"
    if _pause(db, row["device"]) == "recognition":
        return "recognition_paused"
    if db.execute(
        "SELECT 1 FROM enrollments WHERE device=? AND expires>?",
        (row["device"], now_ms()),
    ).fetchone():
        return "door_enrollment"
    if db.execute(
        "SELECT 1 FROM pending_enrollments WHERE device=? AND state='testing' AND id<>?",
        (row["device"], row["id"]),
    ).fetchone():
        return "waiting_other_test"
    return None


def _arm(db, row, cycle, actor="system", auto=True, now=None):
    now = now or now_ms()
    db.execute(
        "UPDATE pending_enrollments SET state='testing',test_expires=?,approved_until=NULL,"
        "test_stats=?,gallery_revision=? WHERE id=?",
        (now + TEST_MS, json.dumps(_fresh_stats(cycle, auto)), revision(db), row["id"]),
    )
    audit(
        db,
        actor,
        "auto_shadow_test_started" if auto else "start_pending_shadow_test",
        f"{row['person']}/pending:{row['id']}/cycle:{cycle}",
    )
    return now + TEST_MS


def pause_testing(db, device):
    """Recognition pause stops a shadow test without losing its conclusion."""
    for row in db.execute(
        "SELECT * FROM pending_enrollments WHERE device=? AND state='testing'",
        (device,),
    ).fetchall():
        stats = _stats(row)
        stats["conclusion"] = "recognition_paused"
        db.execute(
            "UPDATE pending_enrollments SET state='pending',test_expires=NULL,test_stats=? WHERE id=?",
            (json.dumps(stats), row["id"]),
        )


def _try_activate(db, row, actor="system", auto=True):
    """Apply a passing pending sample, or raise _Blocked with no partial write.

    Runs inside a savepoint because shadow_score catches errors inside the
    door-verify transaction: a separation/calibration failure must roll back
    the inserted session/templates, never commit half an activation.
    A passing sample also grants door permission immediately (Hậu's
    decision 01/01/2027) and starts/continues the phone cycle awaiting its
    first real door visit.
    """
    db.execute("SAVEPOINT browser_activate")
    try:
        row = db.execute(
            "SELECT * FROM pending_enrollments WHERE id=?", (row["id"],)
        ).fetchone()
        if not row or row["state"] not in ("approved", "testing"):
            raise _Blocked("not_approved", "Mẫu chưa đạt kiểm tra")
        if row["gallery_revision"] != revision(db):
            raise _Blocked(
                "gallery_changed", "Thư viện mẫu đã đổi, hệ thống sẽ tự kiểm tra lại mẫu"
            )
        if _pause(db, row["device"]) == "recognition":
            raise _Blocked(
                "recognition_paused",
                "Đang tạm tắt nhận diện, mở lại để hệ thống tự áp dụng mẫu",
                transient=True,
            )
        person = db.execute(
            "SELECT consent FROM people WHERE id=?", (row["person"],)
        ).fetchone()
        device = db.execute(
            "SELECT * FROM devices WHERE id=?", (row["device"],)
        ).fetchone()
        if not person or not person[0]:
            raise _Blocked("consent_missing", "Chưa có sự đồng ý thu mẫu")
        if not device or device["simulated"]:
            raise _Blocked("device_unavailable", "Không tìm thấy cửa thật đích")
        if device["manual_until"] and device["manual_until"] > now_ms():
            raise _Blocked(
                "manual_unlock", "Đang có lệnh mở thủ công, hệ thống sẽ tự áp dụng ngay sau đó",
                transient=True,
            )
        before = {
            d["id"]: calibration_state(d, revision(db))
            for d in db.execute("SELECT * FROM devices WHERE simulated=0")
        }
        stats_before = _stats(row)
        sid = db.execute(
            "INSERT INTO enrollment_sessions(person,created_at,label,profile,sample_count,active,source,bins,mode,diagnostics,health) "
            "VALUES(?,?,?,?,?,1,'browser_camera',?,?,?, 'unknown')",
            (
                row["person"],
                now_ms(),
                row["label"],
                PROFILE,
                row["sample_count"],
                row["bins"],
                row["mode"],
                json.dumps({"self_check": stats_before.get("quality"),
                            "old_samples": stats_before.get("old_samples"),
                            "selection": stats_before.get("selection"),
                            "domain_shadow": stats_before.get("domain_shadow")}),
            ),
        ).lastrowid
        db.execute(
            "INSERT INTO templates(person,profile,vector,session,bin,quality,diagnostics) SELECT ?,?,vector,?,bin,quality,diagnostics FROM pending_templates WHERE pending=?",
            (row["person"], PROFILE, sid, row["id"]),
        )
        archived = _archive_excess(db, row["person"])
        _preserve_calibration(db, row["person"])
        auto_recover_calibration(db)
        for d in db.execute("SELECT * FROM devices WHERE simulated=0"):
            if d["threshold"] and not _gallery_separation_ok(db, d["threshold"]):
                raise _Blocked(
                    "separation",
                    "Mẫu web làm các người quá giống nhau, chưa áp dụng; hãy xóa mẫu chờ và thu lại",
                )
            if before.get(d["id"]) in ("current", "legacy") and calibration_state(
                d, revision(db)
            ) not in ("current", "legacy"):
                raise _Blocked(
                    "calibration",
                    "Áp dụng mẫu sẽ làm hiệu chỉnh cửa bị chặn, chưa áp dụng; hãy xóa mẫu chờ và thu lại",
                )
        # Mẫu đạt: áp dụng và cấp quyền vào ngay trong cùng giao dịch.
        db.execute(
            "INSERT OR IGNORE INTO permissions(person,device) VALUES(?,?)",
            (row["person"], row["device"]),
        )
        cycle = _ensure_cycle(db, row["person"], row["device"])
        if cycle["must_use_esp32"]:
            raise _Blocked(
                "must_use_esp32",
                "Đã thu điện thoại 3 lần vẫn mở không được; bắt buộc lấy mẫu bằng ESP32 tại cửa",
            )
        attempt = int(cycle["attempt_count"] or 0)
        if cycle["awaiting_session"] is None:
            attempt = min(PHONE_MAX_ATTEMPTS, attempt + 1)
        db.execute(
            "UPDATE phone_enrollment_cycles SET device=?,attempt_count=?,awaiting_session=?,"
            "awaiting_since=?,failure_frames=0,failure_scores='[]',updated_at=? WHERE person=?",
            (row["device"], attempt, sid, now_ms(), now_ms(), row["person"]),
        )
        stats = _stats(row)
        stats.update(
            conclusion="passed",
            activated_at=now_ms(),
            session=sid,
            attempt=attempt,
            permission_granted=True,
            allowed=True,
            block_reason=None,
            block_message=None,
        )
        # Keep only a short-lived status row for the UI; vectors now live in
        # templates, so drop the pending copies.
        db.execute("DELETE FROM pending_templates WHERE pending=?", (row["id"],))
        db.execute(
            "UPDATE pending_enrollments SET state='activated',test_expires=NULL,approved_until=NULL,"
            "expires=?,test_stats=? WHERE id=?",
            (now_ms() + ACTIVATED_MS, json.dumps(stats), row["id"]),
        )
        audit(
            db,
            actor,
            "auto_activate_browser_enrollment" if auto else "activate_browser_enrollment",
            f"{row['person']}/session:{sid}/archived:{archived}/device:{row['device']}"
            f"/source:browser_camera/attempt:{attempt}/permission:granted"
            f"/quality:{(stats.get('quality') or {}).get('quality_median')}"
            f"/consistency:{(stats.get('quality') or {}).get('consistency_median')}",
        )
        db.execute("RELEASE browser_activate")
        return sid, archived
    except BaseException:
        db.execute("ROLLBACK TO browser_activate")
        db.execute("RELEASE browser_activate")
        raise


def _handle_block(db, row, stats, blocked):
    """Record why a passing sample is not applied; return gate reason or None."""
    stats = dict(stats)
    stats["block_reason"] = blocked.code
    stats["block_message"] = blocked.message
    if blocked.code == "gallery_changed":
        stats["conclusion"] = "gallery_changed"
        db.execute(
            "UPDATE pending_enrollments SET state='pending',test_expires=NULL,approved_until=NULL,test_stats=? WHERE id=?",
            (json.dumps(stats), row["id"]),
        )
        return None
    if blocked.transient:
        stats["conclusion"] = "passed"
        db.execute(
            "UPDATE pending_enrollments SET state='approved',test_expires=NULL,approved_until=?,test_stats=? WHERE id=?",
            (now_ms() + APPROVED_MS, json.dumps(stats), row["id"]),
        )
        return "approved_blocked"
    stats["conclusion"] = "blocked"
    db.execute(
        "UPDATE pending_enrollments SET state='pending',test_expires=NULL,approved_until=NULL,"
        "gallery_revision=?,test_stats=? WHERE id=?",
        (revision(db), json.dumps(stats), row["id"]),
    )
    return None


def maybe_progress_auto(db, device=None, person=None):
    """Advance pending samples by same-camera check, then activate+grant.

    Called after collection, from the pending-list poll, when a pause is
    cleared, and on door frames (retrying transient blocks only in effect:
    a fresh pending row is checked immediately at collection). The door
    shadow test is no longer part of the required flow; it remains a manual
    diagnostic via start_test/shadow_score for state='testing' rows.
    """
    cleanup(db)
    progress = {"armed": [], "activated": [], "blocked": []}
    clauses, args = [], []
    if device is not None:
        clauses.append("device=?")
        args.append(device)
    if person is not None:
        clauses.append("person=?")
        args.append(person)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    def rows(state):
        q = f"SELECT * FROM pending_enrollments{where} AND state=? ORDER BY created_at,id" if where else \
            "SELECT * FROM pending_enrollments WHERE state=? ORDER BY created_at,id"
        return db.execute(q, (*args, state)).fetchall()
    # Legacy rows left in the old door-test flow rejoin the same-camera flow.
    for row in rows("testing"):
        stats = _stats(row)
        if stats.get("auto") is False:
            continue  # manual diagnostic in progress, leave it alone
        stats["conclusion"] = None
        db.execute(
            "UPDATE pending_enrollments SET state='pending',test_expires=NULL,test_stats=? WHERE id=?",
            (json.dumps(stats), row["id"]),
        )
    for row in rows("approved"):
        stats = _stats(row)
        try:
            _try_activate(db, row)
            progress["activated"].append((row["id"], row["person"]))
        except _Blocked as blocked:
            if stats.get("block_reason") != blocked.code:
                audit(db, "system", "auto_activate_blocked",
                      f"{row['person']}/pending:{row['id']}/{blocked.code}")
            _handle_block(db, row, stats, blocked)
            progress["blocked"].append((row["id"], row["person"], blocked.code))
    for row in rows("pending"):
        stats = _stats(row)
        conclusion = stats.get("conclusion")
        if conclusion in ("failed", "self_check_failed"):
            continue
        if conclusion == "blocked" and row["gallery_revision"] == revision(db):
            continue  # recheck only after the gallery actually changes
        cycle = _cycle(db, row["person"])
        if cycle and cycle["must_use_esp32"]:
            stats.update(conclusion="must_use_esp32",
                         block_message="Đã thu điện thoại 3 lần vẫn mở không được; bắt buộc lấy mẫu bằng ESP32 tại cửa")
            db.execute("UPDATE pending_enrollments SET test_stats=? WHERE id=?",
                       (json.dumps(stats), row["id"]))
            progress["blocked"].append((row["id"], row["person"], "must_use_esp32"))
            continue
        passed, check = _self_check(db, row)
        stats.update(check)
        if not passed:
            stats["conclusion"] = "self_check_failed"
            db.execute(
                "UPDATE pending_enrollments SET state='pending',test_expires=NULL,"
                "approved_until=NULL,gallery_revision=?,test_stats=? WHERE id=?",
                (revision(db), json.dumps(stats), row["id"]),
            )
            audit(db, "system", "browser_enrollment_self_check_failed",
                  f"{row['person']}/pending:{row['id']}")
            progress["blocked"].append((row["id"], row["person"], "self_check_failed"))
            continue
        stats["conclusion"] = "passed"
        db.execute(
            "UPDATE pending_enrollments SET state='approved',approved_until=?,"
            "test_expires=NULL,gallery_revision=?,test_stats=? WHERE id=?",
            (now_ms() + APPROVED_MS, revision(db), json.dumps(stats), row["id"]),
        )
        audit(db, "system", "browser_enrollment_self_check_passed",
              f"{row['person']}/pending:{row['id']}")
        try:
            _try_activate(db, row)
            progress["activated"].append((row["id"], row["person"]))
        except _Blocked as blocked:
            audit(db, "system", "auto_activate_blocked",
                  f"{row['person']}/pending:{row['id']}/{blocked.code}")
            _handle_block(db, row, stats, blocked)
            progress["blocked"].append((row["id"], row["person"], blocked.code))
    return progress

def _candidate_score(row, vectors, index):
    """Quality + consistency score for one surplus candidate (higher better)."""
    try:
        diag = json.loads(row["diagnostics"] or "{}")
    except (TypeError, ValueError):
        diag = {}
    if not isinstance(diag, dict):
        diag = {}
    measured = diag.get("quality_score")
    quality = float(measured) if isinstance(measured, (int, float)) else float(row["quality"] or 0)
    score = quality
    face_ratio = diag.get("face_ratio")
    if isinstance(face_ratio, (int, float)):
        score -= abs(float(face_ratio) - 0.32) * 0.8
    for key in ("center_x", "center_y"):
        value = diag.get(key)
        if isinstance(value, (int, float)):
            score -= abs(float(value) - 0.5) * 0.5
    yaw = diag.get("yaw")
    if isinstance(yaw, (int, float)):
        target_yaw = 0.0 if row["bin"] == "frontal" else 0.28
        score -= abs(abs(float(yaw)) - target_yaw) * 0.7
    others = [float(vectors[index] @ vectors[j]) for j in range(len(vectors)) if j != index]
    if others:
        score += float(np.median(others)) * 0.8
    return score


def _select_candidates(rows, target, mode="guided"):
    """Choose the final frontal-majority set from surplus candidates.

    Greedy per-bin selection by measured quality and consistency, with a
    near-duplicate penalty so the set keeps useful diversity. Candidates
    that are not selected are discarded with the collection session; no
    image is ever stored.
    """
    vectors = [unit_vector(row["vector"]) for row in rows]
    usable = [(row, vector) for row, vector in zip(rows, vectors) if vector is not None]
    rows = [row for row, _ in usable]
    vectors = [vector for _, vector in usable]
    base = [_candidate_score(row, vectors, i) for i, row in enumerate(rows)]
    quotas = final_quotas(target) if mode == "guided" else {}
    selected = []

    def pick(indices, quota):
        chosen = []
        pool = list(indices)
        while pool and len(chosen) < quota:
            def value(i):
                penalty = 0.0
                for j in selected + chosen:
                    sim = float(vectors[i] @ vectors[j])
                    if sim > 0.97:
                        penalty += (sim - 0.97) * 8
                    penalty -= sim * 0.15  # mild consistency reward
                return base[i] - penalty
            best = max(pool, key=value)
            chosen.append(best)
            pool.remove(best)
        return chosen

    if quotas:
        for bin_ in GUIDED_BINS:
            indices = [i for i, row in enumerate(rows) if row["bin"] == bin_]
            selected.extend(pick(indices, quotas[bin_]))
        if len(selected) < target:  # defensive: fill from any remaining bin
            rest = [i for i in range(len(rows)) if i not in selected]
            selected.extend(pick(rest, target - len(selected)))
    else:
        selected = pick(list(range(len(rows))), target)
    selected_rows = [rows[i] for i in selected]
    bin_counts = {}
    for row in selected_rows:
        if row["bin"]:
            bin_counts[row["bin"]] = bin_counts.get(row["bin"], 0) + 1
    summary = {
        "candidates": len(rows), "selected": len(selected_rows),
        "target": target, "quotas": quotas, "bin_counts": bin_counts,
        "candidate_score_median": round(float(np.median(base)), 4) if base else None,
    }
    return selected_rows, summary


def _progress(db, token_hash, target=10, mode="guided"):
    rows = db.execute(
        "SELECT bin,COUNT(*) FROM browser_drafts WHERE session=? GROUP BY bin",
        (token_hash,),
    ).fetchall()
    counts = {r[0]: r[1] for r in rows if r[0] in GUIDED_BINS}
    quotas = candidate_quotas(target, mode)
    bins = sorted(counts)
    if mode != "guided":
        total = sum(r[1] for r in rows)
        return {"bins": bins, "counts": counts, "quotas": {},
                "missing": [], "next": None,
                "instruction": "Giữ mặt thẳng, sáng chiếu vào mặt, cách camera khoảng 45–50 cm",
                "ready": total >= candidate_target(target, mode)}
    missing = [b for b in GUIDED_BINS if counts.get(b, 0) < quotas[b]]
    instructions = {
        "frontal": "Nhìn thẳng vào camera, mặt ở giữa khung, cách khoảng 45–50 cm",
        "turn_left": "Quay nhẹ sang trái, vẫn nhìn về phía camera",
        "turn_right": "Quay nhẹ sang phải, vẫn nhìn về phía camera",
    }
    return {
        "bins": bins, "counts": counts, "quotas": quotas,
        "final_quotas": final_quotas(target),
        "missing": missing, "next": missing[0] if missing else None,
        "instruction": instructions[missing[0]] if missing else
        "Đã đủ ứng viên, hệ thống đang chọn bộ mẫu tốt nhất",
        "ready": not missing,
    }


@router.post("/browser-enrollments", status_code=201)
def start_browser(
    payload: BrowserEnrollment, request: Request, actor=Depends(current_admin)
):
    _origin(request)
    if payload.label not in BROWSER_LABELS or payload.mode not in ("guided", "manual"):
        raise HTTPException(
            422, "Thu bằng điện thoại/web bắt buộc chọn Có kính hoặc Không kính")
    token = secrets.token_urlsafe(32)
    lease = secrets.token_urlsafe(24)
    now = now_ms()
    with change(request) as db:
        cleanup(db, now)
        device = db.execute(
            "SELECT * FROM devices WHERE id=?", (payload.device,)
        ).fetchone()
        person = db.execute(
            "SELECT consent FROM people WHERE id=?", (payload.person,)
        ).fetchone()
        if not device or device["simulated"]:
            raise HTTPException(404, "Không tìm thấy cửa thật đích")
        if not person or not person[0]:
            raise HTTPException(409, "Chưa có sự đồng ý thu mẫu")
        if _pause(db, payload.device) == "recognition":
            raise HTTPException(409, "Đang tạm tắt nhận diện")
        cycle = _cycle(db, payload.person)
        if cycle and cycle["must_use_esp32"]:
            raise HTTPException(
                409,
                "Đã thu điện thoại 3 lần vẫn mở không được; bắt buộc lấy mẫu bằng ESP32 tại cửa",
            )
        if db.execute(
            "SELECT 1 FROM enrollments WHERE person=? OR device=?",
            (payload.person, payload.device),
        ).fetchone():
            raise HTTPException(409, "Đang có phiên thu bằng camera cửa")
        if db.execute("SELECT 1 FROM browser_enrollments").fetchone():
            raise HTTPException(409, "Đang có phiên thu bằng camera web")
        if db.execute(
            "SELECT 1 FROM pending_enrollments WHERE person=? AND state<>'activated'",
            (payload.person,),
        ).fetchone():
            raise HTTPException(409, "Người này đã có mẫu web đang tự kiểm tra/chờ áp dụng")
        if db.execute(
            "SELECT COUNT(*) FROM pending_enrollments WHERE state<>'activated'"
        ).fetchone()[0] >= 3:
            raise HTTPException(409, "Đã đủ 3 mẫu chờ toàn hệ thống")
        db.execute(
            "INSERT INTO browser_enrollments VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                _hash(token),
                payload.person,
                payload.device,
                cookie_digest(request),
                _hash(lease),
                now,
                now + COLLECT_MS,
                payload.samples,
                payload.label,
                payload.mode,
                0,
                0,
                None,
                None,
                0,
            ),
        )
        audit(
            db, actor, "start_browser_enrollment",
            f"{payload.person}/{payload.device}/source:browser_camera/label:{payload.label}/mode:{payload.mode}",
        )
    return {
        "token": token,
        "lease": lease,
        "expires": now + COLLECT_MS,
        "target": candidate_target(payload.samples, payload.mode),
        "final_target": payload.samples,
        "bins": list(GUIDED_BINS),
        "quotas": candidate_quotas(payload.samples, payload.mode),
    }


def _session(db, token, request, lease=None):
    row = db.execute(
        "SELECT * FROM browser_enrollments WHERE token_hash=?", (_hash(token),)
    ).fetchone()
    if not row or row["expires"] <= now_ms():
        raise HTTPException(404, "Phiên thu web đã hết hạn")
    if row["admin_session"] != cookie_digest(request):
        raise HTTPException(403, "Phiên thu thuộc phiên đăng nhập khác")
    if lease is not None and not secrets.compare_digest(
        row["lease_hash"], _hash(lease)
    ):
        raise HTTPException(403, "Thẻ trình duyệt không giữ phiên thu")
    return row


@router.delete("/browser-enrollments/{token}")
def cancel_browser(token: str, request: Request, actor=Depends(current_admin)):
    _origin(request)
    with change(request) as db:
        row = _session(db, token, request, request.headers.get("x-lease", ""))
        db.execute(
            "DELETE FROM browser_enrollments WHERE token_hash=?", (row["token_hash"],)
        )
        audit(db, actor, "cancel_browser_enrollment", row["person"])
    return {"ok": True}


def _sample_issue(db, row, blob):
    cur = unit_vector(blob)
    if cur is None:
        return "inconsistent_sample"
    sims = []
    for draft in db.execute(
        "SELECT vector FROM browser_drafts WHERE session=? ORDER BY id",
        (row["token_hash"],),
    ):
        other = unit_vector(draft[0])
        if other is None:
            return "inconsistent_sample"
        sims.append(float(cur @ other))
    if sims:
        if max(sims) >= 0.995:
            return "duplicate_sample"
        if sims[0] < 0.45 or np.median(sims) < 0.45:
            return "inconsistent_sample"
    from .vision import rank_many

    best = rank_many(db, [blob])[0]
    own = db.execute(
        "SELECT 1 FROM templates t LEFT JOIN enrollment_sessions s ON s.id=t.session WHERE t.person=? AND (t.session IS NULL OR s.active=1) LIMIT 1",
        (row["person"],),
    ).fetchone()
    if best.score >= 0.60 and best.person_id != row["person"]:
        return "identity_conflict"
    if own and (best.score < 0.45 or best.score - best.second_score < 0.06):
        return "inconsistent_sample"
    return None


@router.post("/browser-enrollments/{token}/frame")
async def browser_frame(token: str, request: Request, actor=Depends(current_admin)):
    _origin(request)
    # Auth/session/lease/rate checks before reading a large body.
    lease = request.headers.get("x-lease", "")
    seq = request.headers.get("x-frame-seq", "")
    idem = request.headers.get("x-idempotency-key", "")
    if not seq.isdigit() or not idem or len(idem) > 80:
        raise HTTPException(422, "Thiếu thứ tự/khóa khung")
    with request.app.state.store.transaction(False) as db:
        row = _session(db, token, request, lease)
        if row["last_idempotency"] == idem and row["last_result"]:
            return json.loads(row["last_result"])
        if int(seq) <= row["last_seq"]:
            raise HTTPException(409, "Khung cũ hoặc gửi lặp")
        if now_ms() - row["last_frame_at"] < 450:
            raise HTTPException(429, "Thu web tối đa khoảng 2 khung/giây")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY:
            raise HTTPException(413, "Ảnh vượt giới hạn")
    body = bytes(body)
    try:
        with Image.open(BytesIO(body)) as im:
            w, h = im.size
            if (
                im.format != "JPEG"
                or max(w, h) > MAX_SIDE
                or min(w, h) < 32
                or w * h > MAX_PIXELS
                or not 0.5 <= w / h <= 2.0
            ):
                raise ValueError
    except Exception:
        raise HTTPException(422, "Ảnh JPEG không hợp lệ hoặc vượt giới hạn")
    # Door priority: only run web vision when verify lock is immediately free
    # and no door frame is waiting. Door frame arriving during vision waits
    # only for this bounded observation, far below its 4s deadline.
    state = request.app.state
    if getattr(state, "door_waiting", 0) > 0 or not state.verify_lock.acquire(
        blocking=False
    ):
        raise HTTPException(409, "Đang ưu tiên camera cửa, thử lại sau")
    try:
        obs = state.vision.observe(body, enrolling=True, stream="browser-enrollment")
        with change(request) as db:
            cleanup(db)
            row = _session(db, token, request, lease)
            if _pause(db, row["device"]) == "recognition":
                raise HTTPException(409, "Đang tạm tắt nhận diện")
            cycle = _cycle(db, row["person"])
            if cycle and cycle["must_use_esp32"]:
                raise HTTPException(
                    409,
                    "Đã thu điện thoại 3 lần vẫn mở không được; bắt buộc lấy mẫu bằng ESP32 tại cửa",
                )
            result = None
            if obs.count > 1 or obs.reason == "multiple_faces":
                reason = "multiple_faces"
            elif obs.vector is None:
                reason = obs.reason
            else:
                reason = _sample_issue(db, row, obs.vector)
                if not reason:
                    guided = row["mode"] == "guided"
                    b = pose_bin(getattr(obs, "pose", None)) if guided else None
                    quality = float((getattr(obs, "pose", None) or {}).get("score", 0))
                    diag = getattr(obs, "diagnostics", None) or {}
                    diagnostics = json.dumps(diag) if diag else None
                    if guided and b not in GUIDED_BINS:
                        reason = "pose_not_frontal"
                    elif guided and isinstance(diag.get("face_ratio"), (int, float)):
                        if diag["face_ratio"] < 0.18:
                            reason = "move_closer"
                        elif diag["face_ratio"] > 0.52:
                            reason = "move_farther"
                        elif max(abs(diag.get("center_x", 0.5) - 0.5),
                                 abs(diag.get("center_y", 0.5) - 0.5)) > 0.24:
                            reason = "center_face"
                    if not reason and guided:
                        pose = getattr(obs, "pose", None) or {}
                        if abs(float(pose.get("yaw") or 0)) > 0.45:
                            reason = "turn_less"
                        elif abs(float(pose.get("roll") or 0)) > 18:
                            reason = "straighten_head"
                    if not reason and guided:
                        quota = candidate_quotas(row["target"], row["mode"])[b]
                        have = db.execute(
                            "SELECT COUNT(*) FROM browser_drafts WHERE session=? AND bin=?",
                            (row["token_hash"], b),
                        ).fetchone()[0]
                        if have >= quota:
                            reason = "bin_full"
                    alt_vector = None
                    alt_diagnostics = None
                    if not reason and isinstance(state.vision, Vision):
                        normalized, transform_diag = normalized_domain_jpeg(body)
                        if normalized:
                            alt_obs = state.vision.observe(
                                normalized, enrolling=True,
                                stream="browser-enrollment-normalized")
                            if alt_obs.count == 1 and alt_obs.vector is not None:
                                alt_vector = alt_obs.vector
                                alt_diagnostics = json.dumps({
                                    "transform": transform_diag,
                                    "observation": getattr(alt_obs, "diagnostics", None),
                                })
                    if not reason:
                        ins = db.execute(
                            "INSERT OR IGNORE INTO browser_drafts(session,fingerprint,vector,bin,quality,diagnostics,alt_vector,alt_diagnostics) VALUES(?,?,?,?,?,?,?,?)",
                            (
                                row["token_hash"],
                                hashlib.sha256(body).hexdigest(),
                                obs.vector,
                                b,
                                quality,
                                diagnostics,
                                alt_vector,
                                alt_diagnostics,
                            ),
                        )
                        reason = (
                            "sample_collected" if ins.rowcount else "duplicate_sample"
                        )
            count = db.execute(
                "SELECT COUNT(*) FROM browser_drafts WHERE session=?",
                (row["token_hash"],),
            ).fetchone()[0]
            prog = _progress(db, row["token_hash"], row["target"], row["mode"])
            pending_id = None
            if count >= candidate_target(row["target"], row["mode"]) and prog["ready"]:
                drafts = db.execute(
                    "SELECT * FROM browser_drafts WHERE session=? ORDER BY id",
                    (row["token_hash"],),
                ).fetchall()
                selected, selection = _select_candidates(
                    drafts, row["target"], row["mode"])
                selected_bins = sorted({r["bin"] for r in selected if r["bin"]})
                pending_id = db.execute(
                    "INSERT INTO pending_enrollments(person,device,label,mode,bins,sample_count,state,created_at,expires,test_stats) VALUES(?,?,?,?,?,?,'pending',?,?,?)",
                    (
                        row["person"],
                        row["device"],
                        row["label"],
                        row["mode"],
                        json.dumps(selected_bins),
                        len(selected),
                        now_ms(),
                        now_ms() + PENDING_MS,
                        json.dumps({"selection": selection}),
                    ),
                ).lastrowid
                for draft in selected:
                    db.execute(
                        "INSERT INTO pending_templates(pending,vector,bin,quality,diagnostics,alt_vector,alt_diagnostics) VALUES(?,?,?,?,?,?,?)",
                        (pending_id, draft["vector"], draft["bin"],
                         draft["quality"], draft["diagnostics"],
                         draft["alt_vector"], draft["alt_diagnostics"]),
                    )
                db.execute(
                    "DELETE FROM browser_enrollments WHERE token_hash=?",
                    (row["token_hash"],),
                )
                audit(
                    db,
                    actor,
                    "browser_enrollment_pending",
                    f"{row['person']}/pending:{pending_id}/candidates:{selection['candidates']}/selected:{selection['selected']}",
                )
                reason = "pending_created"
                # Automatic flow: check on this same camera right away;
                # passing activates and grants permission, no door trip.
                maybe_progress_auto(db, device=row["device"], person=row["person"])
            auto_state = None
            instruction = None
            allowed = _allowed(db, row["person"], row["device"])
            if pending_id:
                prow = db.execute(
                    "SELECT state,test_stats FROM pending_enrollments WHERE id=?",
                    (pending_id,),
                ).fetchone()
                if prow:
                    auto_state = prow["state"]
                    stats = _stats(prow)
                    conclusion = stats.get("conclusion")
                    allowed = _allowed(db, row["person"], row["device"])
                    if auto_state == "activated":
                        instruction = (
                            "Đã thu xong, hệ thống đã tự kiểm tra bằng camera này: đạt, "
                            "đã áp dụng và cấp quyền vào ngay. Không cần ra cửa xác nhận; "
                            "lần tới ra cửa hệ thống mở theo luồng thường."
                        )
                    elif conclusion == "self_check_failed":
                        instruction = (
                            "Đã thu xong nhưng mẫu chưa đạt kiểm tra: "
                            + "; ".join(stats.get("reasons") or ["hãy thu lại"])
                            + ". Mẫu chưa được áp dụng."
                        )
                    elif conclusion == "recognition_paused" or stats.get("block_reason") == "recognition_paused":
                        instruction = (
                            "Đã thu xong và mẫu đạt kiểm tra. Đang tạm tắt nhận diện; "
                            "mở lại nhận diện, hệ thống sẽ tự áp dụng và cấp quyền ngay."
                        )
                    else:
                        instruction = (
                            "Đã thu xong, hệ thống đang tự kiểm tra mẫu bằng camera này. "
                            "Đạt sẽ tự áp dụng và cấp quyền vào ngay, không cần ra cửa."
                        )
            result = {
                "reason": reason,
                "collected": count,
                "target": candidate_target(row["target"], row["mode"]),
                "final_target": row["target"],
                "progress": prog,
                "pending_id": pending_id,
                "auto_state": auto_state,
                "allowed": allowed,
                "instruction": instruction,
            }
            if not pending_id:
                db.execute(
                    "UPDATE browser_enrollments SET last_seq=?,last_frame_at=?,frame_count=frame_count+1,last_idempotency=?,last_result=? WHERE token_hash=?",
                    (int(seq), now_ms(), idem, json.dumps(result), row["token_hash"]),
                )
            return result
    finally:
        state.verify_lock.release()


@router.get("/browser-enrollments/pending")
def list_pending(
    request: Request, person: int | None = None, actor=Depends(current_admin)
):
    with change(request) as db:
        # The poll itself advances the automatic flow, so a passing sample
        # is applied even if the door camera is momentarily offline.
        progress = maybe_progress_auto(db, person=person)
        q = (
            "SELECT * FROM pending_enrollments"
            + (" WHERE person=?" if person else "")
            + " ORDER BY created_at DESC,id DESC"
        )
        rows = [dict(r) for r in db.execute(q, (person,) if person else ())]
        for r in rows:
            r["test_stats"] = (
                json.loads(r["test_stats"]) if r.get("test_stats") else None
            )
            r["allowed"] = _allowed(db, r["person"], r["device"])
            r["pause"] = _pause(db, r["device"])
            r["phone_cycle"] = cycle_dict(db, r["person"])
    if progress["activated"]:
        state = request.app.state
        state.gallery.clear()
        for _, person_id in progress["activated"]:
            for r in rows:
                if r["person"] == person_id:
                    state.continuity.pop(r["device"], None)
                    state.preview.pop(r["device"], None)
                    state.feedback.pop(r["device"], None)
                    state.visits.pop(r["device"], None)
    return rows


@router.get("/browser-enrollments/phone-cycle")
def phone_cycle(person: int, request: Request, actor=Depends(current_admin)):
    with request.app.state.store.transaction(False) as db:
        if not db.execute("SELECT 1 FROM people WHERE id=?", (person,)).fetchone():
            raise HTTPException(404, "Không tìm thấy người dùng")
        return cycle_dict(db, person)


class CycleReset(BaseModel):
    person: int
    reason: str = Field(min_length=3, max_length=200)


@router.post("/browser-enrollments/phone-cycle/reset")
def reset_cycle(payload: CycleReset, request: Request, actor=Depends(current_admin)):
    """Admin clears the phone cycle with a recorded reason."""
    _origin(request)
    with change(request) as db:
        if not db.execute("SELECT 1 FROM people WHERE id=?", (payload.person,)).fetchone():
            raise HTTPException(404, "Không tìm thấy người dùng")
        reset_phone_cycle(db, payload.person)
        audit(db, actor, "reset_phone_enrollment_cycle",
              f"{payload.person}/{payload.reason.strip()}")
        return cycle_dict(db, payload.person)


@router.get("/browser-enrollments/ambiguous")
def list_ambiguous(request: Request, person: int | None = None,
                   actor=Depends(current_admin)):
    with request.app.state.store.transaction(False) as db:
        q = ("SELECT a.*,p.name AS person_name FROM ambiguous_visits a "
             "JOIN people p ON p.id=a.person WHERE a.state='pending'"
             + (" AND a.person=?" if person else "") + " ORDER BY a.id")
        rows = []
        for r in db.execute(q, (person,) if person else ()):
            item = dict(r)
            scores = json.loads(item.pop("scores") or "[]")
            item["best"] = max(scores) if scores else None
            item["median"] = round(float(np.median(scores)), 4) if scores else None
            rows.append(item)
        return rows


@router.post("/browser-enrollments/ambiguous/{visit_id}/{decision}")
def decide_ambiguous(visit_id: int, decision: str, request: Request,
                     actor=Depends(current_admin)):
    """Admin confirms an ambiguous visit was this person (counts as one
    failed phone cycle) or dismisses it as someone else (counts nothing)."""
    _origin(request)
    if decision not in ("confirm", "dismiss"):
        raise HTTPException(404, "Quyết định không hợp lệ")
    with change(request) as db:
        row = db.execute(
            "SELECT * FROM ambiguous_visits WHERE id=? AND state='pending'", (visit_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "Không còn lượt mơ hồ chờ xác nhận này")
        cycle = _cycle(db, row["person"])
        if decision == "confirm":
            if not cycle or cycle["awaiting_session"] != row["awaiting_session"]:
                raise HTTPException(409, "Chu kỳ mẫu đã thay đổi, không tính lượt này nữa")
            device = db.execute(
                "SELECT threshold FROM devices WHERE id=?", (row["device"],)
            ).fetchone()
            threshold = max(0.72, (device["threshold"] if device else None) or 0.72)
            _fail_cycle(db, cycle, json.loads(row["scores"] or "[]"), threshold,
                        actor=actor, source="ambiguous_confirmed")
        db.execute(
            "UPDATE ambiguous_visits SET state=?,decided_by=?,decided_at=? WHERE id=?",
            ("confirmed" if decision == "confirm" else "dismissed", actor, now_ms(), visit_id),
        )
        audit(db, actor, f"ambiguous_visit_{decision}",
              f"{row['person']}/visit:{visit_id}")
        return {"ok": True, "decision": decision,
                "phone_cycle": cycle_dict(db, row["person"])}


@router.post("/browser-enrollments/pending/{pid}/test")
def start_test(pid: int, request: Request, actor=Depends(current_admin)):
    """Legacy/manual retest endpoint; the web UI no longer needs it."""
    _origin(request)
    with change(request) as db:
        cleanup(db)
        row = db.execute(
            "SELECT * FROM pending_enrollments WHERE id=?", (pid,)
        ).fetchone()
        if not row or row["state"] not in ("pending", "approved"):
            raise HTTPException(409, "Mẫu chờ không ở trạng thái thử được")
        block = _arm_block(db, row)
        if block == "recognition_paused":
            raise HTTPException(409, "Đang tạm tắt nhận diện")
        if block:
            raise HTTPException(409, "Chưa thử tại cửa được lúc này")
        cycle = int(_stats(row).get("cycle") or 0)
        expires = _arm(db, row, cycle + 1, actor=actor, auto=False)
    return {
        "ok": True,
        "expires": expires,
        "instruction": f"Bỏ {SHADOW_WARMUP} khung đầu khi vào khung, rồi chấm {SHADOW_MIN}–{SHADOW_TARGET} khung. Đứng giữa khung 45–50 cm, mặt thẳng trước camera cửa",
        "warmup": SHADOW_WARMUP,
        "target": SHADOW_TARGET,
    }


@router.delete("/browser-enrollments/pending/{pid}")
def delete_pending(pid: int, request: Request, actor=Depends(current_admin)):
    _origin(request)
    with change(request) as db:
        row = db.execute(
            "SELECT state FROM pending_enrollments WHERE id=?", (pid,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "Không tìm thấy mẫu chờ")
        if row["state"] == "activated":
            raise HTTPException(409, "Mẫu đã kích hoạt, không còn là mẫu chờ")
        db.execute("DELETE FROM pending_enrollments WHERE id=?", (pid,))
        audit(db, actor, "delete_pending_enrollment", pid)
    return {"ok": True}


def _hypothetical_rank(db, row, obs):
    """Rank the door face against the gallery as it would be after activation."""
    device = db.execute(
        "SELECT * FROM devices WHERE id=?", (row["device"],)
    ).fetchone()
    threshold = max(0.72, (device["threshold"] if device else None) or 0.72)
    margin = (device["margin"] if device else None) or 0.06
    # Victim if activation would archive excess: oldest active, prefer duplicate label.
    active = db.execute(
        "SELECT * FROM enrollment_sessions WHERE person=? AND active=1 ORDER BY created_at,id",
        (row["person"],),
    ).fetchall()
    victim = None
    if len(active) >= 3:
        counts = {}
        for x in active:
            counts[x["label"]] = counts.get(x["label"], 0) + 1
        victim = next(
            (x["id"] for x in active if counts[x["label"]] > 1), active[0]["id"]
        )
    weights = session_weights(db)
    gallery = {}
    # Active sessions all score at full weight, before and after activation:
    # alternating appearance states (glasses / no glasses) must not be
    # discounted for being enrolled earlier.
    shifted = {}
    for person, vector, session in db.execute(
        "SELECT t.person,t.vector,t.session FROM templates t JOIN people p ON t.person=p.id "
        "LEFT JOIN enrollment_sessions s ON s.id=t.session "
        "WHERE p.consent=1 AND t.profile=? AND (t.session IS NULL OR s.active=1)",
        (PROFILE,),
    ):
        if session == victim:
            continue
        w = (
            shifted.get(session, weights.get(session, 1.0))
            if person == row["person"]
            else weights.get(session, 1.0)
        )
        gallery.setdefault(person, []).append(
            (np.frombuffer(vector, dtype="<f4"), w)
        )
    for (vector,) in db.execute(
        "SELECT vector FROM pending_templates WHERE pending=?", (row["id"],)
    ):
        gallery.setdefault(row["person"], []).append(
            (np.frombuffer(vector, dtype="<f4"), 1.0)
        )
    rank = CompiledGallery(gallery, 128, metric="cosine").match_many(
        [np.frombuffer(obs.vector, dtype="<f4")], threshold=-1, margin=0
    )[0]
    return rank, threshold, margin


def shadow_score(db, device, obs, door_enrolling=False):
    """Advance a manual diagnostic shadow test for one door frame.

    Returns a gate dict {"persons": {person: (reason, presumed)}, "activated": bool}
    or None. The gate only ever withholds a grant for the test subject while
    testing/blocked, and relabels an unauthorized just-activated subject;
    it never grants anything and never changes permission. Once activated,
    an authorized subject opens through the normal pipeline immediately.
    """
    gate = {}
    activated = False
    try:
        cleanup(db)
        # Just-activated but still unauthorized: keep the door result clear
        # (and silent) instead of a generic denied beep. Granting permission
        # lifts this on the very next frame.
        for row in db.execute(
            "SELECT * FROM pending_enrollments WHERE device=? AND state='activated'",
            (device["id"],),
        ).fetchall():
            if not _allowed(db, row["person"], row["device"]):
                gate[row["person"]] = ("auto_activated_hold", False)
        if door_enrolling:
            return {"persons": gate, "activated": False} if gate else None
        if _pause(db, device["id"]) == "recognition":
            return None  # history keeps paused_recognition; nothing advances
        progress = maybe_progress_auto(db, device=device["id"])
        for _, person_id in progress["activated"]:
            gate[person_id] = ("auto_activated", True)
            activated = True
        for _, person_id, _code in progress["blocked"]:
            gate.setdefault(person_id, ("approved_blocked", False))
        row = db.execute(
            "SELECT * FROM pending_enrollments WHERE device=? AND state='testing' AND test_expires>? "
            "ORDER BY id DESC LIMIT 1",
            (device["id"], now_ms()),
        ).fetchone()
        if not row:
            # Presence-triggered retest after the automatic windows timed
            # out: only a face that already matches the pending sample
            # reasonably can rearm, so passers-by cannot fail the sample.
            if obs.count == 1 and obs.vector is not None:
                waiting = db.execute(
                    "SELECT * FROM pending_enrollments WHERE device=? AND state='pending' "
                    "ORDER BY created_at,id",
                    (device["id"],),
                ).fetchall()
                for cand in waiting:
                    stats = _stats(cand)
                    if stats.get("conclusion") != "timeout" or stats.get("auto") is not False:
                        continue  # presence rearm is manual-diagnostic only
                    if int(stats.get("cycle") or 0) >= MAX_CYCLES:
                        continue
                    if _arm_block(db, cand):
                        continue
                    rank, threshold, _margin = _hypothetical_rank(db, cand, obs)
                    if (
                        rank.person_id == cand["person"]
                        and rank.score >= max(0.60, threshold - 0.12)
                        and rank.score - rank.second_score >= 0.03
                    ):
                        _arm(db, cand, int(stats.get("cycle") or 0) + 1, auto=False)
                        gate[cand["person"]] = ("shadow_testing", True)
                        break
            return {"persons": gate, "activated": activated} if gate else None
        gate[row["person"]] = ("shadow_testing", False)
        if obs.count != 1 or obs.vector is None:
            return {"persons": gate, "activated": activated}
        if row["gallery_revision"] != revision(db):
            stats = _stats(row)
            stats["conclusion"] = "gallery_changed"
            db.execute(
                "UPDATE pending_enrollments SET state='pending',test_expires=NULL,test_stats=? WHERE id=?",
                (json.dumps(stats), row["id"]),
            )
            maybe_progress_auto(db, device=device["id"])
            return {"persons": gate, "activated": activated}
        rank, threshold, margin = _hypothetical_rank(db, row, obs)
        stats = _stats(row)
        # A confidently recognized other person is not the test subject:
        # do not consume warmup or scored frames for them.
        if (
            rank.person_id not in (None, row["person"])
            and rank.score >= threshold
            and rank.score - rank.second_score >= margin
        ):
            stats["other_skipped"] = int(stats.get("other_skipped") or 0) + 1
            db.execute(
                "UPDATE pending_enrollments SET test_stats=? WHERE id=?",
                (json.dumps(stats), row["id"]),
            )
            gate.pop(row["person"], None)
            return {"persons": gate, "activated": activated} if gate else None
        gate[row["person"]] = ("shadow_testing", True)
        if int(stats.get("skipped") or 0) < SHADOW_WARMUP:
            stats["skipped"] = int(stats.get("skipped") or 0) + 1
            stats.setdefault("warmup", SHADOW_WARMUP)
            stats.setdefault("target", SHADOW_TARGET)
            db.execute(
                "UPDATE pending_enrollments SET test_stats=? WHERE id=?",
                (json.dumps(stats), row["id"]),
            )
            return {"persons": gate, "activated": activated}
        passed_frame = (
            rank.person_id == row["person"]
            and rank.score >= threshold
            and rank.score - rank.second_score >= margin
        )
        stats.setdefault("scores", []).append(round(float(rank.score), 4))
        stats.setdefault("margins", []).append(
            round(float(rank.score - rank.second_score), 4)
        )
        stats["passes"] = int(stats.get("passes") or 0) + int(passed_frame)
        stats["consecutive"] = (
            int(stats.get("consecutive") or 0) + 1 if passed_frame else 0
        )
        stats["max_consecutive"] = max(
            int(stats.get("max_consecutive") or 0), stats["consecutive"]
        )
        stats["threshold"] = threshold
        stats["margin"] = margin
        scores = sorted(stats["scores"])
        n = len(scores)
        approved = (
            n >= SHADOW_MIN
            and float(np.median(scores)) >= threshold + 0.03
            and scores[max(0, int(n * 0.1) - 1)] >= threshold
            and stats["passes"] / n >= 0.7
            and stats["max_consecutive"] >= 2
        )
        failed = not approved and n >= SHADOW_TARGET
        stats["median"] = round(float(np.median(scores)), 4) if scores else None
        if approved:
            stats["conclusion"] = "passed"
            db.execute(
                "UPDATE pending_enrollments SET state='approved',approved_until=?,test_expires=NULL,test_stats=? WHERE id=?",
                (now_ms() + APPROVED_MS, json.dumps(stats), row["id"]),
            )
            try:
                _try_activate(db, row)
                gate[row["person"]] = ("auto_activated", True)
                activated = True
            except _Blocked as blocked:
                audit(
                    db, "system", "auto_activate_blocked",
                    f"{row['person']}/pending:{row['id']}/{blocked.code}",
                )
                reason = _handle_block(db, row, stats, blocked)
                if reason:
                    gate[row["person"]] = (reason, True)
                else:
                    gate.pop(row["person"], None)
                    if blocked.code == "gallery_changed":
                        maybe_progress_auto(db, device=device["id"])
                        gate[row["person"]] = ("shadow_testing", True)
            return {"persons": gate, "activated": activated} if gate else None
        stats["conclusion"] = "failed" if failed else None
        db.execute(
            "UPDATE pending_enrollments SET state=?,test_expires=?,test_stats=? WHERE id=?",
            (
                "pending" if failed else "testing",
                None if failed else row["test_expires"],
                json.dumps(stats),
                row["id"],
            ),
        )
        if failed:
            audit(
                db, "system", "auto_shadow_test_failed",
                f"{row['person']}/pending:{row['id']}",
            )
            gate.pop(row["person"], None)
            return {"persons": gate, "activated": activated} if gate else None
        return {"persons": gate, "activated": activated}
    except Exception:
        # The door decision must never depend on the shadow test succeeding.
        log.exception("automatic shadow test failed for device %s", device["id"])
        return {"persons": gate, "activated": activated} if gate else None


@router.post("/browser-enrollments/pending/{pid}/activate")
def activate(pid: int, request: Request, actor=Depends(current_admin)):
    """Legacy/manual activation; the automatic flow normally beats it."""
    _origin(request)
    state = request.app.state
    if not state.verify_lock.acquire(timeout=2):
        raise HTTPException(409, "Cửa đang xử lý, thử lại sau")
    try:
        with change(request) as db:
            cleanup(db)
            row = db.execute(
                "SELECT * FROM pending_enrollments WHERE id=?", (pid,)
            ).fetchone()
            if not row or row["state"] != "approved":
                raise HTTPException(
                    409, "Mẫu chưa đạt kiểm tra"
                )
            try:
                sid, archived = _try_activate(db, row, actor=actor, auto=False)
            except _Blocked as blocked:
                raise HTTPException(409, blocked.message)
            allowed = _allowed(db, row["person"], row["device"])
            device_id = row["device"]
        state.gallery.clear()
        state.continuity.pop(device_id, None)
        state.preview.pop(device_id, None)
        state.feedback.pop(device_id, None)
        state.visits.pop(device_id, None)
        return {"ok": True, "session": sid, "archived": archived, "allowed": allowed}
    finally:
        state.verify_lock.release()
