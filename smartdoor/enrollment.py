from hashlib import sha256
import json
import numpy as np
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field
from .admin import change, current_admin, router
from .storage import audit, now_ms
from .vision import PROFILE, calibration_state, rank_many, revision


class Enrollment(BaseModel):
    device: str
    person: int
    samples: int = Field(default=5, ge=5, le=10)


def expire(db, now):
    db.execute("DELETE FROM enrollments WHERE expires<=?", (now,))


@router.post("/enrollments", status_code=201)
def start(payload: Enrollment, request: Request, actor=Depends(current_admin)):
    with change(request) as db:
        expire(db, now_ms())
        if db.execute(
            "SELECT 1 FROM events WHERE device=? AND decision='GRANTED' AND time>?",
            (payload.device, now_ms() - 5000),
        ).fetchone():
            raise HTTPException(409, "Đợi lệnh mở trước kết thúc")
        person = db.execute("SELECT consent FROM people WHERE id=?", (payload.person,)).fetchone()
        if not person or not person[0]:
            raise HTTPException(409, "Chưa có sự đồng ý thu mẫu")
        if db.execute(
            "SELECT 1 FROM enrollments WHERE device=? OR person=?", (payload.device, payload.person)
        ).fetchone():
            raise HTTPException(409, "Thiết bị hoặc người này đang có phiên thu mẫu")
        db.execute(
            "INSERT INTO enrollments VALUES(?,?,?,?)",
            (payload.device, payload.person, now_ms() + 180_000, payload.samples),
        )
        db.execute(
            "UPDATE devices SET empty_since=NULL,manual_until=NULL WHERE id=?", (payload.device,)
        )
        epochs = request.app.state.enrollment_epoch
        epochs[payload.device] = epochs.get(payload.device, 0) + 1
        request.app.state.continuity.pop(payload.device, None)
        request.app.state.preview.pop(payload.device, None)
        audit(db, actor, "start_enrollment", f"{payload.person}/{payload.device}")
    return {"target": payload.samples}


@router.delete("/enrollments/{device}")
def cancel(device: str, request: Request, actor=Depends(current_admin)):
    with change(request) as db:
        db.execute("DELETE FROM enrollments WHERE device=?", (device,))
        request.app.state.preview.pop(device, None)
        request.app.state.feedback.pop(device, None)
        audit(db, actor, "cancel_enrollment", device)
    return {"ok": True}


# Enrollment checks are separate from the device's access threshold.
MIN_CONSISTENCY = 0.45
NEAR_DUPLICATE = 0.995
OTHER_PROFILE_WARNING = 0.60


def unit_vector(blob):
    if len(blob) != 128 * 4:
        return None
    values = np.frombuffer(blob, dtype="<f4").astype(np.float64)
    norm = np.linalg.norm(values)
    return values / norm if np.isfinite(norm) and norm > 1e-8 else None


def sample_issue(db, session, blob):
    current = unit_vector(blob)
    if current is None:
        return "inconsistent_sample"
    similarities = []
    for profile, draft in db.execute(
        "SELECT profile,vector FROM drafts WHERE device=? ORDER BY id", (session["device"],)
    ):
        other = unit_vector(draft)
        if other is None or profile != PROFILE:
            return "inconsistent_sample"
        similarities.append(float(current @ other))
    if similarities:
        if max(similarities) >= NEAR_DUPLICATE:
            return "duplicate_sample"
        # Require both the first sample and a majority, preventing gradual identity drift.
        if similarities[0] < MIN_CONSISTENCY or np.median(similarities) < MIN_CONSISTENCY:
            return "inconsistent_sample"
    best = rank_many(db, [blob])[0]
    own = db.execute("SELECT 1 FROM templates WHERE person=? AND profile=? LIMIT 1",
                     (session["person"], PROFILE)).fetchone()
    if best.score >= OTHER_PROFILE_WARNING and best.person_id != session["person"]:
        return "identity_conflict"
    if own and (best.score < MIN_CONSISTENCY or best.score - best.second_score < 0.06):
        return "inconsistent_sample"
    return None


def collect(db, session, observation, jpeg):
    if observation.count > 1 or observation.reason == "multiple_faces":
        return "multiple_faces"
    if observation.vector is None:
        return observation.reason
    device = session["device"]
    issue = sample_issue(db, session, observation.vector)
    if issue:
        return issue
    result = db.execute(
        "INSERT OR IGNORE INTO drafts(device,fingerprint,profile,vector) VALUES(?,?,?,?)",
        (device, sha256(jpeg).hexdigest(), PROFILE, observation.vector),
    )
    if not result.rowcount:
        return "duplicate_sample"
    count = db.execute("SELECT COUNT(*) FROM drafts WHERE device=?", (device,)).fetchone()[0]
    if count < session["target"]:
        return "sample_collected"
    # Re-enrolling the same person must not silently break recognition:
    # every new sample already passed the own-template consistency gate in
    # sample_issue(), so a currently-valid calibration (threshold/margin
    # unchanged) transfers to the new gallery revision. First-time
    # enrollment, or a device whose calibration is already stale/missing,
    # still requires the guided recalibration before automatic opening.
    device_row = db.execute("SELECT * FROM devices WHERE id=?", (device,)).fetchone()
    own_templates = db.execute(
        "SELECT COUNT(*) FROM templates WHERE person=? AND profile=?",
        (session["person"], PROFILE),
    ).fetchone()[0]
    transfer = (
        own_templates > 0
        and device_row is not None
        and not device_row["simulated"]
        and calibration_state(device_row, revision(db)) == "current"
    )
    db.execute("DELETE FROM templates WHERE person=?", (session["person"],))
    db.execute(
        "INSERT INTO templates(person,profile,vector) SELECT ?,profile,vector FROM drafts WHERE device=?",
        (session["person"], device),
    )
    if transfer:
        metadata = json.loads(device_row["calibration"] or "{}")
        metadata["transferred_from_revision"] = metadata.get("gallery_revision")
        metadata["gallery_revision"] = revision(db)
        metadata["transferred_at"] = now_ms()
        db.execute(
            "UPDATE devices SET calibration=? WHERE id=?",
            (json.dumps(metadata), device),
        )
        audit(db, device, "transfer_calibration", session["person"])
    audit(db, device, "finish_enrollment", session["person"])
    db.execute("DELETE FROM enrollments WHERE device=?", (device,))
    return "enrollment_complete"
