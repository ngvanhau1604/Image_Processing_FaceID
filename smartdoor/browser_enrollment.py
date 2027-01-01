"""Browser-camera enrollment: collect to pending, shadow-test at door, activate separately.

Web camera never authenticates/unlocks. ESP32 door remains sole verifier.
Pending vectors live outside templates, so gallery revision/calibration/weights
do not change before activation.
"""

import hashlib
import json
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
    db.execute(
        "UPDATE pending_enrollments SET state='pending',approved_until=NULL,test_stats=NULL WHERE state='approved' AND approved_until<=?",
        (now,),
    )
    db.execute("DELETE FROM pending_enrollments WHERE expires<=?", (now,))


def _pause(db, device):
    r = db.execute(
        "SELECT pause_mode,pause_until FROM devices WHERE id=?", (device,)
    ).fetchone()
    if r and r[0] and (r[1] is None or r[1] > now_ms()):
        return r[0]
    return None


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
            "SELECT 1 FROM pending_enrollments WHERE person=?", (payload.person,)
        ).fetchone():
            raise HTTPException(409, "Người này đã có mẫu web chờ thử/kích hoạt")
        if db.execute("SELECT COUNT(*) FROM pending_enrollments").fetchone()[0] >= 3:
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
            result = {
                "reason": reason,
                "collected": count,
                "target": row["target"],
                "progress": prog,
                "pending_id": pending_id,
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
        cleanup(db)
        q = (
            "SELECT * FROM pending_enrollments"
            + (" WHERE person=?" if person else "")
            + " ORDER BY created_at DESC"
        )
        rows = [dict(r) for r in db.execute(q, (person,) if person else ())]
        for r in rows:
            r["test_stats"] = (
                json.loads(r["test_stats"]) if r.get("test_stats") else None
            )
        return rows


@router.post("/browser-enrollments/pending/{pid}/test")
def start_test(pid: int, request: Request, actor=Depends(current_admin)):
    _origin(request)
    now = now_ms()
    with change(request) as db:
        cleanup(db, now)
        row = db.execute(
            "SELECT * FROM pending_enrollments WHERE id=?", (pid,)
        ).fetchone()
        if not row or row["state"] not in ("pending", "approved"):
            raise HTTPException(409, "Mẫu chờ không ở trạng thái thử được")
        if _pause(db, row["device"]) != "unlock":
            raise HTTPException(409, "Hãy tạm tắt mở cửa trước khi thử mẫu tại cửa")
        db.execute(
            "UPDATE pending_enrollments SET state='testing',test_expires=?,test_stats=?,gallery_revision=? WHERE id=?",
            (
                now + TEST_MS,
                json.dumps(
                    {
                        "scores": [],
                        "margins": [],
                        "passes": 0,
                        "consecutive": 0,
                        "max_consecutive": 0,
                        "skipped": 0,
                        "warmup": SHADOW_WARMUP,
                        "target": SHADOW_TARGET,
                        "conclusion": None,
                    }
                ),
                revision(db),
                pid,
            ),
        )
        audit(db, actor, "start_pending_shadow_test", pid)
    return {
        "ok": True,
        "expires": now + TEST_MS,
        "instruction": f"Bỏ {SHADOW_WARMUP} khung đầu khi vào khung, rồi chấm {SHADOW_MIN}–{SHADOW_TARGET} khung. Đứng giữa khung 45–50 cm, mặt thẳng trước camera cửa",
        "warmup": SHADOW_WARMUP,
        "target": SHADOW_TARGET,
    }


@router.delete("/browser-enrollments/pending/{pid}")
def delete_pending(pid: int, request: Request, actor=Depends(current_admin)):
    _origin(request)
    with change(request) as db:
        if not db.execute(
            "DELETE FROM pending_enrollments WHERE id=?", (pid,)
        ).rowcount:
            raise HTTPException(404, "Không tìm thấy mẫu chờ")
        audit(db, actor, "delete_pending_enrollment", pid)
    return {"ok": True}


def shadow_score(db, device, obs):
    """Score hypothetical post-activation gallery; never affects door decision."""
    try:
        cleanup(db)
        row = db.execute(
            "SELECT * FROM pending_enrollments WHERE device=? AND state='testing' AND test_expires>? ORDER BY id DESC LIMIT 1",
            (device["id"], now_ms()),
        ).fetchone()
        if not row or obs.count != 1 or obs.vector is None:
            return
        if row["gallery_revision"] != revision(db):
            db.execute(
                "UPDATE pending_enrollments SET state='pending',test_expires=NULL,test_stats=NULL WHERE id=?",
                (row["id"],),
            )
            return
        stats0 = json.loads(row["test_stats"] or "{}")
        if stats0.get("skipped", 0) < SHADOW_WARMUP:
            stats0["skipped"] = stats0.get("skipped", 0) + 1
            stats0.setdefault("warmup", SHADOW_WARMUP)
            stats0.setdefault("target", SHADOW_TARGET)
            db.execute(
                "UPDATE pending_enrollments SET test_stats=? WHERE id=?",
                (json.dumps(stats0), row["id"]),
            )
            return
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
            "SELECT t.person,t.vector,t.session FROM templates t JOIN people p ON t.person=p.id LEFT JOIN enrollment_sessions s ON s.id=t.session WHERE p.consent=1 AND t.profile=? AND (t.session IS NULL OR s.active=1)",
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
        threshold = max(0.72, device["threshold"] or 0.72)
        margin = device["margin"] or 0.06
        passed = (
            rank.person_id == row["person"]
            and rank.score >= threshold
            and rank.score - rank.second_score >= margin
        )
        stats = json.loads(
            row["test_stats"]
            or '{"scores":[],"margins":[],"passes":0,"consecutive":0,"max_consecutive":0}'
        )
        stats["scores"].append(round(float(rank.score), 4))
        stats["margins"].append(round(float(rank.score - rank.second_score), 4))
        stats["passes"] += int(passed)
        stats["consecutive"] = stats["consecutive"] + 1 if passed else 0
        stats["max_consecutive"] = max(stats["max_consecutive"], stats["consecutive"])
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
        stats["conclusion"] = "passed" if approved else "failed" if failed else None
        db.execute(
            "UPDATE pending_enrollments SET state=?,approved_until=?,test_expires=?,test_stats=? WHERE id=?",
            (
                "approved" if approved else "pending" if failed else "testing",
                now_ms() + APPROVED_MS if approved else None,
                None if approved or failed else row["test_expires"],
                json.dumps(stats),
                row["id"],
            ),
        )
    except Exception:
        pass


@router.post("/browser-enrollments/pending/{pid}/activate")
def activate(pid: int, request: Request, actor=Depends(current_admin)):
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
            if (
                not row
                or row["state"] != "approved"
                or (row["approved_until"] or 0) <= now_ms()
            ):
                raise HTTPException(
                    409, "Mẫu chưa đạt thử tại cửa hoặc đã hết hạn duyệt"
                )
            if row["gallery_revision"] != revision(db):
                raise HTTPException(409, "Thư viện mẫu đã đổi, hãy thử lại tại cửa")
            if _pause(db, row["device"]) != "unlock":
                raise HTTPException(409, "Hãy tạm tắt mở cửa khi kích hoạt")
            person = db.execute(
                "SELECT consent FROM people WHERE id=?", (row["person"],)
            ).fetchone()
            device = db.execute(
                "SELECT * FROM devices WHERE id=?", (row["device"],)
            ).fetchone()
            if not person or not person[0] or not device:
                raise HTTPException(409, "Người/thiết bị không còn hợp lệ")
            if device["manual_until"] and device["manual_until"] > now_ms():
                raise HTTPException(409, "Đang có lệnh mở thủ công")
            before = {
                d["id"]: calibration_state(d, revision(db))
                for d in db.execute("SELECT * FROM devices WHERE simulated=0")
            }
            sid = db.execute(
                "INSERT INTO enrollment_sessions(person,created_at,label,profile,sample_count,active,source,bins,mode) VALUES(?,?,?,?,?,1,'browser_camera',?,?)",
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
                (row["person"], PROFILE, sid, pid),
            )
            archived = _archive_excess(db, row["person"])
            _preserve_calibration(db, row["person"])
            auto_recover_calibration(db)
            for d in db.execute("SELECT * FROM devices WHERE simulated=0"):
                if d["threshold"] and not _gallery_separation_ok(db, d["threshold"]):
                    raise HTTPException(409, "Mẫu web làm tách biệt người không đạt")
                if before.get(d["id"]) in ("current", "legacy") and calibration_state(
                    d, revision(db)
                ) not in ("current", "legacy"):
                    raise HTTPException(409, "Kích hoạt sẽ làm hiệu chỉnh cửa bị chặn")
            db.execute(
                "UPDATE devices SET manual_until=NULL,manual_actor=NULL WHERE id=?",
                (row["device"],),
            )
            db.execute("DELETE FROM pending_enrollments WHERE id=?", (pid,))
            audit(
                db,
                actor,
                "activate_browser_enrollment",
                f"{row['person']}/session:{sid}/archived:{archived}",
            )
        state.gallery.clear()
        state.continuity.pop(row["device"], None)
        state.preview.pop(row["device"], None)
        state.feedback.pop(row["device"], None)
        state.visits.pop(row["device"], None)
        return {"ok": True, "session": sid, "archived": archived}
    finally:
        state.verify_lock.release()
