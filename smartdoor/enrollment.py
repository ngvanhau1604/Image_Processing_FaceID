from hashlib import sha256
import json
import numpy as np
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field
from .admin import change, current_admin, router
from .storage import audit, now_ms
from .vision import PROFILE, calibration_state, rank_many, revision, session_weights


LABELS={"thuong","kinh","khong-kinh","sang-yeu","xa","khac"}
BINS=("frontal","turn_left","turn_right","tilt_left","tilt_right","up","down")
BIN_TEXT={"frontal":"Nhìn thẳng vào camera","turn_left":"Quay nhẹ sang trái","turn_right":"Quay nhẹ sang phải","tilt_left":"Nghiêng đầu sang trái","tilt_right":"Nghiêng đầu sang phải","up":"Ngửa mặt lên một chút","down":"Cúi mặt xuống một chút"}

class Enrollment(BaseModel):
    device: str
    person: int
    samples: int = Field(default=5, ge=5, le=10)
    label: str = "thuong"
    mode: str = "manual"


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
        device = db.execute("SELECT pause_mode,pause_until FROM devices WHERE id=?", (payload.device,)).fetchone()
        if device and device["pause_mode"] == "recognition" and (device["pause_until"] is None or device["pause_until"] > now_ms()):
            raise HTTPException(409, "Đang tạm tắt nhận diện, hãy mở lại trước khi thu mẫu")
        person = db.execute("SELECT consent FROM people WHERE id=?", (payload.person,)).fetchone()
        if not person or not person[0]:
            raise HTTPException(409, "Chưa có sự đồng ý thu mẫu")
        if db.execute(
            "SELECT 1 FROM enrollments WHERE device=? OR person=?", (payload.device, payload.person)
        ).fetchone() or db.execute("SELECT 1 FROM browser_enrollments WHERE person=? OR device=?", (payload.person, payload.device)).fetchone():
            raise HTTPException(409, "Thiết bị hoặc người này đang có phiên thu mẫu")
        if db.execute(
            "SELECT 1 FROM pending_enrollments WHERE device=? AND state IN ('testing','approved')",
            (payload.device,),
        ).fetchone():
            raise HTTPException(409, "Đang tự kiểm tra mẫu camera web tại cửa, đợi kết luận rồi thu tiếp")
        if payload.label not in LABELS or payload.mode not in ("guided","manual"):
            raise HTTPException(422, "Nhãn hoặc chế độ thu mẫu không hợp lệ")
        db.execute(
            "INSERT INTO enrollments(device,person,expires,target,label,mode,started_at) VALUES(?,?,?,?,?,?,?)",
            (payload.device, payload.person, now_ms() + 180_000, payload.samples, payload.label, payload.mode, now_ms()),
        )
        db.execute(
            "UPDATE devices SET empty_since=NULL,manual_until=NULL WHERE id=?", (payload.device,)
        )
        epochs = request.app.state.enrollment_epoch
        epochs[payload.device] = epochs.get(payload.device, 0) + 1
        request.app.state.continuity.pop(payload.device, None)
        request.app.state.preview.pop(payload.device, None)
        audit(db, actor, "start_enrollment", f"{payload.person}/{payload.device}")
    return {"target": payload.samples, "label": payload.label, "mode": payload.mode, "bins": list(BINS)}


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


def pose_bin(pose):
    if not pose:
        return "frontal"
    roll,yaw,pitch=pose.get("roll",0),pose.get("yaw",0),pose.get("pitch",0)
    if yaw <= -0.18:
        return "turn_left"
    if yaw >= 0.18:
        return "turn_right"
    if roll <= -10:
        return "tilt_left"
    if roll >= 10:
        return "tilt_right"
    if pitch <= 0.32:
        return "up"
    if pitch >= 0.62:
        return "down"
    return "frontal"

def progress(db, device):
    rows=db.execute("SELECT bin,COUNT(*) FROM drafts WHERE device=? GROUP BY bin",(device,)).fetchall()
    bins=sorted({r[0] for r in rows if r[0] in BINS})
    missing=[b for b in BINS if b not in bins]
    return {"bins":bins,"missing":missing,"next":missing[0] if missing else None,
            "instruction":BIN_TEXT[missing[0]] if missing else "Đã đủ góc, giữ yên để bổ sung mẫu",
            "ready":len(bins)>=5 and {"frontal","turn_left","turn_right"} <= set(bins)}

def _apply_transfer(db, device, person, row, mode="same_person"):
    metadata=json.loads(row["calibration"] or "{}")
    metadata["transferred_from_revision"]=metadata.get("gallery_revision")
    metadata["gallery_revision"]=revision(db)
    metadata["transferred_at"]=now_ms()
    metadata["transfer_mode"]=mode
    db.execute("UPDATE devices SET calibration=? WHERE id=?",(json.dumps(metadata),device))
    audit(db,device,"transfer_calibration",person)

def _archive_excess(db, person):
    archived=[]
    while True:
        active=db.execute("SELECT * FROM enrollment_sessions WHERE person=? AND active=1 ORDER BY created_at,id",(person,)).fetchall()
        if len(active)<=3:
            break
        counts={}
        for x in active:
            counts[x["label"]]=counts.get(x["label"],0)+1
        # A session proven weak at the door is archived before a good session
        # of another appearance state; it is marked, never silently deleted.
        def victim_key(x):
            health=x["health"] if "health" in x.keys() else "unknown"
            return (0 if health=="weak" else 1,
                    0 if counts[x["label"]]>1 else 1,
                    0 if x["source"]=="browser_camera" else 1,
                    x["created_at"], x["id"])
        victim=min(active, key=victim_key)
        db.execute("UPDATE enrollment_sessions SET active=0 WHERE id=?",(victim["id"],))
        archived.append(victim["id"])
    return archived

@router.get("/people/{person}/enrollment-sessions")
def list_sessions(person:int, request:Request, actor=Depends(current_admin)):
    with request.app.state.store.transaction(False) as db:
        weights=session_weights(db)
        rows=[dict(r) for r in db.execute("SELECT * FROM enrollment_sessions WHERE person=? ORDER BY created_at DESC,id DESC",(person,))]
        for row in rows:
            row["weight"]=weights.get(row["id"]) if row["active"] else None
            samples=db.execute(
                "SELECT vector,bin,quality,diagnostics FROM templates WHERE session=? ORDER BY id",
                (row["id"],)).fetchall()
            vectors=[unit_vector(s["vector"]) for s in samples]
            vectors=[v for v in vectors if v is not None]
            pair=[float(vectors[i]@vectors[j]) for i in range(len(vectors))
                  for j in range(i+1,len(vectors))]
            bins={}
            for s in samples:
                if s["bin"]:
                    bins[s["bin"]]=bins.get(s["bin"],0)+1
            row["bin_counts"]=bins
            row["consistency"]={
                "median":round(float(np.median(pair)),4) if pair else None,
                "p25":round(float(np.percentile(pair,25)),4) if pair else None,
                "p10":round(float(np.percentile(pair,10)),4) if pair else None,
            }
            for key in ("diagnostics","health_reason"):
                try:
                    row[key]=json.loads(row[key]) if row.get(key) else None
                except (TypeError,ValueError):
                    row[key]=None
        return rows

def _preserve_calibration(db, person):
    # Active-set changes alter gallery meaning; bump revision and transfer
    # currently-valid calibrations when the person still has active samples.
    own=db.execute("SELECT COUNT(*) FROM templates t LEFT JOIN enrollment_sessions s ON s.id=t.session WHERE t.person=? AND (t.session IS NULL OR s.active=1)",(person,)).fetchone()[0]
    before=revision(db)
    devices=db.execute("SELECT * FROM devices WHERE simulated=0").fetchall()
    valid=[d for d in devices if own and calibration_state(d,before)=="current"]
    db.execute("UPDATE gallery_state SET revision=revision+1 WHERE id=1")
    for d in valid:
        _apply_transfer(db,d["id"],person,d)

@router.post("/enrollment-sessions/{sid}/reactivate")
def reactivate(sid:int, request:Request, actor=Depends(current_admin)):
    with change(request) as db:
        row=db.execute("SELECT * FROM enrollment_sessions WHERE id=?",(sid,)).fetchone()
        if not row:
            raise HTTPException(404,"Không tìm thấy phiên mẫu")
        db.execute("UPDATE enrollment_sessions SET active=1,created_at=? WHERE id=?",(now_ms(),sid))
        archived=_archive_excess(db,row["person"])
        _preserve_calibration(db,row["person"])
        auto_recover_calibration(db)
        audit(db,actor,"reactivate_enrollment_session",sid)
        request.app.state.gallery.clear()
    return {"ok":True,"archived":archived}

@router.delete("/enrollment-sessions/{sid}")
def delete_session(sid:int, request:Request, actor=Depends(current_admin)):
    with change(request) as db:
        row=db.execute("SELECT * FROM enrollment_sessions WHERE id=?",(sid,)).fetchone()
        if not row:
            raise HTTPException(404,"Không tìm thấy phiên mẫu")
        db.execute("DELETE FROM templates WHERE session=?",(sid,))
        db.execute("DELETE FROM enrollment_sessions WHERE id=?",(sid,))
        _preserve_calibration(db,row["person"])
        auto_recover_calibration(db)
        audit(db,actor,"delete_enrollment_session",sid)
        request.app.state.gallery.clear()
    return {"ok":True}

def _active_vectors(db):
    rows=db.execute("SELECT t.person,t.vector FROM templates t LEFT JOIN enrollment_sessions s ON s.id=t.session WHERE t.profile=? AND (t.session IS NULL OR s.active=1)",(PROFILE,)).fetchall()
    out={}
    for person,blob in rows:
        v=unit_vector(blob)
        if v is not None:
            out.setdefault(person,[]).append(v)
    return out

def _max_cross_similarity(vectors, others):
    best=-1.0
    for v in vectors:
        for group in others:
            for o in group:
                best=max(best,float(v@o))
    return best

def _gallery_separation_ok(db, threshold):
    """Every pair of different people must stay below the access threshold,
    and each person's samples must be mutually consistent."""
    groups=_active_vectors(db)
    people=sorted(groups)
    for i,a in enumerate(people):
        own=groups[a]
        if len(own)>=2:
            sims=[float(own[x]@own[y]) for x in range(len(own)) for y in range(x+1,len(own))]
            if float(np.median(sims))<MIN_CONSISTENCY:
                return False
        for b in people[i+1:]:
            if _max_cross_similarity(groups[a],[groups[b]])>=threshold:
                return False
    return True

def _reuse_previous(db, row, actor, mode):
    """Reuse a stale calibration unchanged when safety checks pass.

    Threshold/margin are camera+model properties measured with known and
    UNKNOWN sessions; gallery changes alone do not change the camera.
    Reuse happens only when the stored metadata is intact, every pair of
    people stays below the access threshold, and each person's samples are
    mutually consistent. The threshold is never lowered. Returns True when
    the device is calibrated for the current gallery afterwards.
    """
    if calibration_state(row, revision(db)) != "stale":
        return calibration_state(row, revision(db)) in ("current", "legacy")
    try:
        metadata = json.loads(row["calibration"] or "{}")
    except (TypeError, ValueError):
        return False
    threshold, margin = row["threshold"], row["margin"]
    if (threshold is None or margin is None or row["profile"] != PROFILE
            or not isinstance(metadata, dict)
            or metadata.get("profile") != PROFILE
            or metadata.get("threshold") != threshold
            or metadata.get("margin") != margin):
        return False
    if not _gallery_separation_ok(db, threshold):
        return False
    _apply_transfer(db, row["id"], actor, row, mode=mode)
    audit(db, actor, "recover_calibration_auto" if mode == "auto_reuse_previous"
          else "recover_calibration_web", row["id"])
    return True


def auto_recover_calibration(db, actor="auto"):
    """Friendliest default: silently restore stale calibrations that pass
    the safety checks, at startup and after enrollment/session changes.
    Devices that fail stay blocked with clear web guidance; no button or
    terminal step exists in the normal flow."""
    recovered = []
    for row in db.execute("SELECT * FROM devices WHERE simulated=0").fetchall():
        if _reuse_previous(db, row, actor, "auto_reuse_previous"):
            recovered.append(row["id"])
    return recovered


@router.post("/devices/{device}/calibration/reuse-previous")
def reuse_previous_calibration(device:str, request:Request, actor=Depends(current_admin)):
    """Manual retry kept for the rare case auto recovery could not pass."""
    with change(request) as db:
        row=db.execute("SELECT * FROM devices WHERE id=?",(device,)).fetchone()
        if not row or row["simulated"]:
            raise HTTPException(404,"Không tìm thấy thiết bị thật")
        if calibration_state(row,revision(db))!="stale":
            raise HTTPException(409,"Hiệu chỉnh không ở trạng thái cũ; không cần khôi phục")
        if not _reuse_previous(db,row,actor,"reuse_previous_web"):
            raise HTTPException(409,"Mẫu các người quá giống nhau hoặc hiệu chỉnh cũ không hợp lệ; cần hiệu chỉnh đầy đủ với người lạ")
        request.app.state.gallery.clear()
        threshold,margin=row["threshold"],row["margin"]
    return {"ok":True,"threshold":threshold,"margin":margin}

def collect(db, session, observation, jpeg):
    if observation.count > 1 or observation.reason == "multiple_faces":
        return "multiple_faces"
    if observation.vector is None:
        return observation.reason
    device = session["device"]
    issue = sample_issue(db, session, observation.vector)
    if issue:
        return issue
    guided = (session["mode"] if "mode" in session.keys() else "manual") == "guided"
    b = pose_bin(getattr(observation,"pose",None)) if guided else None
    quality = float((getattr(observation,"pose",None) or {}).get("score",0))
    diagnostics=json.dumps(getattr(observation,"diagnostics",None)) if getattr(observation,"diagnostics",None) else None
    existing = db.execute("SELECT id,quality FROM drafts WHERE device=? AND bin=?",(device,b)).fetchone() if guided and b else None
    count = db.execute("SELECT COUNT(*) FROM drafts WHERE device=?",(device,)).fetchone()[0]
    if existing and count >= session["target"]:
        if quality <= existing["quality"]:
            return "duplicate_sample"
        db.execute("DELETE FROM drafts WHERE id=?",(existing["id"],))
        count-=1
    result=db.execute("INSERT OR IGNORE INTO drafts(device,fingerprint,profile,vector,bin,quality,diagnostics) VALUES(?,?,?,?,?,?,?)",
        (device,sha256(jpeg).hexdigest(),PROFILE,observation.vector,b,quality,diagnostics))
    if not result.rowcount:
        return "duplicate_sample"
    count=db.execute("SELECT COUNT(*) FROM drafts WHERE device=?",(device,)).fetchone()[0]
    prog=progress(db,device)
    if count < session["target"] or (guided and not prog["ready"]):
        return "sample_collected"
    device_row=db.execute("SELECT * FROM devices WHERE id=?",(device,)).fetchone()
    own=db.execute("SELECT COUNT(*) FROM templates t LEFT JOIN enrollment_sessions s ON s.id=t.session WHERE t.person=? AND t.profile=? AND (t.session IS NULL OR s.active=1)",(session["person"],PROFILE)).fetchone()[0]
    calibrated=bool(device_row is not None and not device_row["simulated"] and calibration_state(device_row,revision(db))=="current")
    if calibrated and not own:
        # New person: threshold/margin belong to camera+model, already measured
        # with UNKNOWN sessions. Reuse them only if the new samples cannot match
        # another profile at/above the access threshold; otherwise stop before
        # touching the gallery so existing users keep working.
        drafts=[unit_vector(r[0]) for r in db.execute("SELECT vector FROM drafts WHERE device=?",(device,))]
        others=[v for pid,v in _active_vectors(db).items() if pid!=session["person"]]
        if _max_cross_similarity([d for d in drafts if d is not None],others)>=device_row["threshold"]:
            return "identity_conflict"
    transfer=calibrated
    label=session["label"] if "label" in session.keys() else "thuong"
    mode=session["mode"] if "mode" in session.keys() else "manual"
    sid=db.execute("INSERT INTO enrollment_sessions(person,created_at,label,profile,sample_count,active,source,bins,mode) VALUES(?,?,?,?,?,1,'door_camera',?,?)",
        (session["person"],now_ms(),label,PROFILE,count,json.dumps(prog["bins"]),mode)).lastrowid
    db.execute("INSERT INTO templates(person,profile,vector,session,bin,quality,diagnostics) SELECT ?,profile,vector,?,bin,quality,diagnostics FROM drafts WHERE device=?",(session["person"],sid,device))
    archived=_archive_excess(db,session["person"])
    if transfer:
        _apply_transfer(db,device,session["person"],device_row,
                        mode="same_person" if own else "new_person")
    else:
        auto_recover_calibration(db)
    # ESP32 enrollment satisfies the mandatory-ESP32 rule and clears the
    # phone cycle for future enrollments.
    db.execute("UPDATE phone_enrollment_cycles SET attempt_count=0,awaiting_session=NULL,awaiting_since=NULL,must_use_esp32=0,failure_frames=0,failure_scores='[]',last_failure=NULL,last_failure_at=NULL,updated_at=? WHERE person=?",(now_ms(),session["person"]))
    audit(db,device,"finish_enrollment",f"{session['person']}/session:{sid}/archived:{archived}")
    db.execute("DELETE FROM enrollments WHERE device=?",(device,))
    return "enrollment_complete"
