"""Browser-camera enrollment with automatic door shadow test and activation.

Collect on phone/laptop web camera, then the system shadow-tests the sample
at the ESP32 door by itself. A passing sample is activated immediately; a
person who already has door permission can then open the door through the
normal confirm/interlock pipeline. Activation never grants permission.
Web camera never authenticates/unlocks. ESP32 door remains sole verifier.
Pending vectors live outside templates, so gallery revision/calibration/weights
do not change before activation.
"""

import hashlib
import json
import logging
import secrets
from io import BytesIO
import numpy as np
from fastapi import Depends, HTTPException, Request
from PIL import Image
from pydantic import BaseModel, Field
from ai_pipeline.gallery import CompiledGallery
from .admin import change, cookie_digest, current_admin, router
from .enrollment import (
    BIN_TEXT,
    BINS,
    LABELS,
    _archive_excess,
    _gallery_separation_ok,
    _preserve_calibration,
    auto_recover_calibration,
    pose_bin,
    unit_vector,
)
from .storage import audit, now_ms
from .vision import PROFILE, calibration_state, revision, session_weights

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
MAX_CYCLES = 6  # presence-triggered retests after timeout are also bounded
log = logging.getLogger(__name__)


class BrowserEnrollment(BaseModel):
    person: int
    device: str
    samples: int = Field(default=10, ge=5, le=10)
    label: str = "thuong"
    mode: str = "guided"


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
    Permission rows are deliberately untouched.
    """
    db.execute("SAVEPOINT browser_activate")
    try:
        row = db.execute(
            "SELECT * FROM pending_enrollments WHERE id=?", (row["id"],)
        ).fetchone()
        if not row or row["state"] not in ("approved", "testing"):
            raise _Blocked("not_approved", "Mẫu chưa đạt kiểm tra tại cửa")
        if row["gallery_revision"] != revision(db):
            raise _Blocked(
                "gallery_changed", "Thư viện mẫu đã đổi, hệ thống sẽ kiểm tra lại tại cửa"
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
        sid = db.execute(
            "INSERT INTO enrollment_sessions(person,created_at,label,profile,sample_count,active,source,bins,mode) "
            "VALUES(?,?,?,?,?,1,'browser_camera',?,?)",
            (
                row["person"],
                now_ms(),
                row["label"],
                PROFILE,
                row["sample_count"],
                row["bins"],
                row["mode"],
            ),
        ).lastrowid
        db.execute(
            "INSERT INTO templates(person,profile,vector,session) SELECT ?,?,vector,? FROM pending_templates WHERE pending=?",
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
        stats = _stats(row)
        stats.update(
            conclusion="passed",
            activated_at=now_ms(),
            session=sid,
            allowed=_allowed(db, row["person"], row["device"]),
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
            f"{row['person']}/session:{sid}/archived:{archived}",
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
    """Advance automatic pending samples: activate passing, arm waiting.

    Called after collection, from the pending-list poll, when a pause is
    cleared, and on door frames. Failed samples are never retested
    automatically; timeout samples rearm for a bounded number of windows
    here and by subject presence at the door afterwards.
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
    for row in db.execute(
        f"SELECT * FROM pending_enrollments{where} AND state='approved' ORDER BY created_at,id"
        if where
        else "SELECT * FROM pending_enrollments WHERE state='approved' ORDER BY created_at,id",
        args,
    ).fetchall():
        stats = _stats(row)
        try:
            _try_activate(db, row)
            progress["activated"].append((row["id"], row["person"]))
        except _Blocked as blocked:
            if stats.get("block_reason") != blocked.code:
                audit(
                    db, "system", "auto_activate_blocked",
                    f"{row['person']}/pending:{row['id']}/{blocked.code}",
                )
            _handle_block(db, row, stats, blocked)
            progress["blocked"].append((row["id"], row["person"], blocked.code))
    for row in db.execute(
        f"SELECT * FROM pending_enrollments{where} AND state='pending' ORDER BY created_at,id"
        if where
        else "SELECT * FROM pending_enrollments WHERE state='pending' ORDER BY created_at,id",
        args,
    ).fetchall():
        stats = _stats(row)
        conclusion = stats.get("conclusion")
        cycle = int(stats.get("cycle") or 0)
        if conclusion == "failed":
            continue
        if conclusion == "blocked" and row["gallery_revision"] == revision(db):
            continue  # retest only after the gallery actually changes
        if conclusion == "timeout" and cycle >= AUTO_CYCLES:
            continue  # subject presence at the door rearms from here
        if cycle >= MAX_CYCLES and conclusion not in (None,):
            continue
        block = _arm_block(db, row)
        if block:
            if conclusion != block:
                stats["conclusion"] = block
                db.execute(
                    "UPDATE pending_enrollments SET test_stats=? WHERE id=?",
                    (json.dumps(stats), row["id"]),
                )
            continue
        _arm(db, row, cycle + 1)
        progress["armed"].append((row["id"], row["person"]))
    return progress


def _progress(db, token_hash):
    rows = db.execute(
        "SELECT bin,COUNT(*) FROM browser_drafts WHERE session=? GROUP BY bin",
        (token_hash,),
    ).fetchall()
    bins = sorted({r[0] for r in rows if r[0] in BINS})
    missing = [b for b in BINS if b not in bins]
    return {
        "bins": bins,
        "missing": missing,
        "next": missing[0] if missing else None,
        "instruction": BIN_TEXT[missing[0]]
        if missing
        else "Đã đủ góc, giữ yên để bổ sung mẫu",
        "ready": len(bins) >= 5 and {"frontal", "turn_left", "turn_right"} <= set(bins),
    }


@router.post("/browser-enrollments", status_code=201)
def start_browser(
    payload: BrowserEnrollment, request: Request, actor=Depends(current_admin)
):
    _origin(request)
    if payload.label not in LABELS or payload.mode not in ("guided", "manual"):
        raise HTTPException(422, "Nhãn/chế độ không hợp lệ")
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
            db, actor, "start_browser_enrollment", f"{payload.person}/{payload.device}"
        )
    return {
        "token": token,
        "lease": lease,
        "expires": now + COLLECT_MS,
        "target": payload.samples,
        "bins": list(BINS),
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
                    count = db.execute(
                        "SELECT COUNT(*) FROM browser_drafts WHERE session=?",
                        (row["token_hash"],),
                    ).fetchone()[0]
                    existing = (
                        db.execute(
                            "SELECT id,quality FROM browser_drafts WHERE session=? AND bin=?",
                            (row["token_hash"], b),
                        ).fetchone()
                        if guided and b
                        else None
                    )
                    if existing and count >= row["target"]:
                        if quality <= existing["quality"]:
                            reason = "duplicate_sample"
                        else:
                            db.execute(
                                "DELETE FROM browser_drafts WHERE id=?",
                                (existing["id"],),
                            )
                            count -= 1
                    if not reason:
                        ins = db.execute(
                            "INSERT OR IGNORE INTO browser_drafts(session,fingerprint,vector,bin,quality) VALUES(?,?,?,?,?)",
                            (
                                row["token_hash"],
                                hashlib.sha256(body).hexdigest(),
                                obs.vector,
                                b,
                                quality,
                            ),
                        )
                        reason = (
                            "sample_collected" if ins.rowcount else "duplicate_sample"
                        )
            count = db.execute(
                "SELECT COUNT(*) FROM browser_drafts WHERE session=?",
                (row["token_hash"],),
            ).fetchone()[0]
            prog = _progress(db, row["token_hash"])
            pending_id = None
            if count >= row["target"] and (row["mode"] != "guided" or prog["ready"]):
                pending_id = db.execute(
                    "INSERT INTO pending_enrollments(person,device,label,mode,bins,sample_count,state,created_at,expires) VALUES(?,?,?,?,?,?,'pending',?,?)",
                    (
                        row["person"],
                        row["device"],
                        row["label"],
                        row["mode"],
                        json.dumps(prog["bins"]),
                        count,
                        now_ms(),
                        now_ms() + PENDING_MS,
                    ),
                ).lastrowid
                db.execute(
                    "INSERT INTO pending_templates(pending,vector,bin,quality) SELECT ?,vector,bin,quality FROM browser_drafts WHERE session=?",
                    (pending_id, row["token_hash"]),
                )
                db.execute(
                    "DELETE FROM browser_enrollments WHERE token_hash=?",
                    (row["token_hash"],),
                )
                audit(
                    db,
                    actor,
                    "browser_enrollment_pending",
                    f"{row['person']}/pending:{pending_id}",
                )
                reason = "pending_created"
                # Automatic flow: enter the door shadow test right away.
                # Passing there activates without any further button.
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
                    conclusion = _stats(prow).get("conclusion")
                    if auto_state == "testing":
                        instruction = (
                            "Đã thu xong. Hệ thống đang tự kiểm tra tại cửa: đứng giữa khung "
                            "45–50 cm trước ESP32, mặt thẳng. Đạt sẽ tự kích hoạt"
                            + (" và mở cửa ngay." if allowed else
                               "; người này chưa có quyền vào nên cửa chưa mở.")
                        )
                    elif conclusion == "recognition_paused":
                        instruction = (
                            "Đã thu xong. Đang tạm tắt nhận diện; mở lại nhận diện rồi "
                            "đứng trước ESP32, hệ thống sẽ tự kiểm tra và tự kích hoạt nếu đạt."
                        )
                    else:
                        instruction = (
                            "Đã thu xong. Đứng giữa khung 45–50 cm trước ESP32, mặt thẳng; "
                            "hệ thống sẽ tự kiểm tra và tự kích hoạt nếu đạt."
                        )
            result = {
                "reason": reason,
                "collected": count,
                "target": row["target"],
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
    # Existing active weights shift down one rank for this person.
    person_sessions = [
        x["id"]
        for x in sorted(
            active, key=lambda x: (x["created_at"], x["id"]), reverse=True
        )
        if x["id"] != victim
    ]
    shifted = {
        sid: (1.00, 0.98, 0.96)[min(i + 1, 2)]
        for i, sid in enumerate(person_sessions)
    }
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
    """Advance the automatic shadow test for one door frame.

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
                    if stats.get("conclusion") != "timeout":
                        continue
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
                        _arm(db, cand, int(stats.get("cycle") or 0) + 1)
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
                    409, "Mẫu chưa đạt kiểm tra tại cửa"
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
