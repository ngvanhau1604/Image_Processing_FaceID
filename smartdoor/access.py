import asyncio
import hmac
from starlette.requests import ClientDisconnect
import json
import logging
from collections import defaultdict
from time import monotonic
from hashlib import sha256
import sqlite3
from dataclasses import dataclass
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from .admin import change, current_admin
from .enrollment import collect, expire
from .feedback import Feedback
from .protocol import (
    BENCH_REST, SIM_REST, PULSE, VERIFY, DEVICE, HEX, WINDOW, Ticket, response_text,
    COMMAND_TTL, CONFIRM_WINDOW_MS,
)
from .storage import audit, now_ms
from .vision import MAX_BYTES, PROFILE, Vision, rank_many, revision, calibration_state

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")


@dataclass
class Decision:
    status: str
    reason: str
    person: int | None = None
    actor: str | None = None
    score: float | None = None
    runner_up: float | None = None
    candidate: int | None = None
    waiting: frozenset[int] = frozenset()
    remaining_ms: int = 0
    admitted: frozenset[int] = frozenset()


@dataclass(frozen=True)
class Visit:
    grant: int
    people: frozenset[int]
    revision: int
    until: float


def keep_visit(state, db, device, ticket, result, continuous, session, disabled, version):
    """One successful verification buys one turn. Never store an executable command."""
    name = ticket.device
    prior = state.visits.pop(name, None)
    if disabled or session or not continuous or (result.status == "ERROR" and result.reason != "ai_unavailable"):
        return result
    now = now_ms()
    if not prior and not result.waiting:
        return result
    last = last_grant(db, device)
    if not last or last["execution"] != "stopped" or last["boot"] != ticket.boot:
        return result
    left = rest_remaining(last, device, now)
    if prior and (prior.grant != last["id"] or prior.revision != version or monotonic() > prior.until):
        prior = None
    people = set(result.waiting)
    if prior:
        people.update(prior.people)
    if not people:
        return result
    allowed = {r[0] for r in db.execute(
        "SELECT person FROM permissions JOIN people ON person=people.id WHERE device=? AND consent=1", (name,)
    )}
    people = frozenset(people & allowed)
    if not people or (not device["simulated"] and calibration_state(device, version) not in ("legacy", "current")):
        return result
    guard = interlock(db, device, now)
    if guard == "cooldown" and left:
        state.visits[name] = Visit(last["id"], people, version,
                                  prior.until if prior else monotonic()+(left+CONFIRM_WINDOW_MS)/1000)
        return Decision("DENIED", "cooldown", min(people), waiting=people, remaining_ms=left)
    if guard in (None, "single_pulse") and not left:
        # Fresh signed exchange, including if the latest camera frame lost the face.
        return Decision("GRANTED", "authorized_wait", min(people), admitted=people)
    return result


FRESH_MS = 3500
OFFLINE_MS = 10000


class RequestTiming:
    """Measure through the last ASGI body write, including thread-pool dispatch."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != VERIFY:
            return await self.app(scope, receive, send)
        start = monotonic()
        stats = scope["timing"] = {}

        async def timed_send(message):
            if message["type"] == "http.response.start":
                stats["status"] = message["status"]
                stats["ready_ms"] = round(1000*(monotonic()-start), 1)
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                total = 1000*(monotonic()-start)
                log.debug("verify %s send_ms=%.1f total_ms=%.1f",
                          stats, total-stats["ready_ms"], total)

        await self.app(scope, receive, timed_send)


async def bounded_body(request: Request):
    limit = MAX_BYTES if request.url.path == VERIFY else 160
    data = bytearray()
    start = monotonic()
    try:
        async with asyncio.timeout(WINDOW / 1000):
            async for chunk in request.stream():
                if len(data) + len(chunk) > limit:
                    raise HTTPException(413, "Nội dung vượt giới hạn")
                data.extend(chunk)
    except (ClientDisconnect, TimeoutError) as exc:
        reason = "client_disconnect" if isinstance(exc, ClientDisconnect) else "body_timeout"
        counts = request.app.state.transport
        counts[reason] += 1
        log.warning("%s count=%d path=%s received=%d elapsed_ms=%.1f",
                    reason, counts[reason], request.url.path, len(data), 1000*(monotonic()-start))
        raise HTTPException(499 if isinstance(exc, ClientDisconnect) else 408, reason) from None
    if request.headers.get("content-length", str(len(data))) != str(len(data)):
        request.app.state.transport["length_mismatch"] += 1
        raise HTTPException(400, "length_mismatch")
    request.scope.setdefault("timing", {}).update(body_ms=round(1000*(monotonic()-start), 1), size=len(data))
    return bytes(data)


def authenticate(request, db, body):
    headers = request.headers
    try:
        ticket = Ticket(
            headers["x-device"],
            headers["x-boot"],
            headers["x-request"],
            headers["x-nonce"],
            int(headers["x-sent"]),
        )
        signature = headers["x-signature"]
    except (KeyError, ValueError):
        raise HTTPException(401, "Invalid device headers")
    if not DEVICE.fullmatch(ticket.device) or not all(
        HEX.fullmatch(v) for v in (ticket.boot, ticket.request, ticket.nonce)
    ):
        raise HTTPException(401, "Invalid identifiers")
    device = db.execute("SELECT * FROM devices WHERE id=?", (ticket.device,)).fetchone()
    if not device or (not device["simulated"] and request.url.scheme != "https"):
        raise HTTPException(401, "Invalid device or transport")
    if len(signature) != 64 or not signature.isascii():
        raise HTTPException(401, "Invalid signature")
    if not hmac.compare_digest(ticket.signature(device["secret"], request.url.path, body), signature):
        raise HTTPException(401, "Invalid signature")
    now = now_ms()
    if not now - WINDOW <= ticket.sent <= now + 1000:
        log.warning("expired_request device=%s age_ms=%d", ticket.device, now-ticket.sent)
        raise HTTPException(401, "Expired request")
    db.execute("DELETE FROM receipts WHERE time<?", (now - 60_000,))
    try:
        db.execute("INSERT INTO receipts VALUES(?,?,?,?)", (ticket.device, ticket.request, ticket.nonce, now))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Duplicate request")
    if (
        request.url.path == VERIFY
        and db.execute(
            "SELECT 1 FROM events WHERE device=? AND request=?", (ticket.device, ticket.request)
        ).fetchone()
    ):
        raise HTTPException(409, "Duplicate access attempt")
    return device, ticket


@dataclass(frozen=True)
class FaceResult:
    reason: str
    person: int | None = None


def recognize(db, device, obs, cache, version):
    """Position matches the preview box. A candidate below threshold is never a label."""
    probes = obs.probes or ((obs,) if obs.vector is not None else ())
    ranks = rank_many(db, [p.vector for p in probes if p.vector is not None], cache)
    calibrated = calibration_state(device, version) in ("current", "legacy")
    threshold, margin = (device["threshold"], device["margin"]) if calibrated else (0.45, 0.06)
    results = []
    permitted = set()
    if ranks:
        permitted = {r[0] for r in db.execute("SELECT person FROM permissions WHERE device=?", (device["id"],))}
    valid = iter(ranks)
    for probe in probes:
        if probe.vector is None:
            results.append(FaceResult(probe.reason))
            continue
        rank = next(valid)
        log.debug("match best=%.3f second=%.3f threshold=%.3f margin=%.3f",
                  rank.score, rank.second_score, threshold, margin)
        if not calibrated and not device["simulated"]:
            results.append(FaceResult("calibration_required"))
        elif rank.person_id is None or rank.score < threshold:
            results.append(FaceResult("unknown"))
        elif rank.score - rank.second_score < margin:
            results.append(FaceResult("ambiguous"))
        else:
            allowed = rank.person_id in permitted
            results.append(FaceResult("permitted" if allowed else "permission_denied", rank.person_id))
    # Calibration consumes only a single-face frame's raw ranking.
    scores = {}
    if len(probes) == 1 and ranks:
        rank = ranks[0]
        scores = dict(score=rank.score, runner_up=rank.second_score, candidate=rank.person_id)
    return results, scores


def last_grant(db, device):
    return db.execute(
        "SELECT * FROM events WHERE device=? AND decision='GRANTED' ORDER BY id DESC LIMIT 1",
        (device["id"],),
    ).fetchone()


def rest_remaining(last, device, now):
    rest = SIM_REST if device["simulated"] else BENCH_REST
    return max(0, max(last["time"] + PULSE, last["stopped_at"] or 0) + rest - now)


def interlock(db, device, now):
    last = last_grant(db, device)
    if not last:
        return None
    rest = SIM_REST if device["simulated"] else BENCH_REST
    age = now - last["time"]
    if age < PULSE:
        return "block_active"
    if last["execution"] != "stopped":
        # No blind retry after a lost ACK. A different boot still observes the
        # maximum command lifetime, pulse and off time of the previous boot.
        if last["boot"] == device["boot"] or age < COMMAND_TTL + PULSE + rest:
            return "awaiting_stop"
    elif not device["simulated"] and (last["pulse_ms"] or 0) > PULSE:
        return "pulse_overrun"
    if rest_remaining(last, device, now):
        return "cooldown"
    if not device["simulated"] and device["held"]:
        return "single_pulse"
    return None


def served_people(db, device, obs, faces, guard, same_boot, now):
    """Hold everyone admitted together. A new visitor may enter after the shared rest."""
    name = device["id"]
    served = dict(db.execute("SELECT person,absent_since FROM served WHERE device=?", (name,)))
    had_served = bool(served)
    known = {f.person for f in faces if f.person is not None}
    reliable = obs.reason == "no_face" or (
        faces and len(faces) >= obs.count and all(
            f.reason in ("permitted", "permission_denied") for f in faces
        )
    )
    can_release = reliable and guard in ("single_pulse", "cooldown")
    continuous = same_boot and 0 <= now - (device["last_seen"] or 0) <= CONFIRM_WINDOW_MS
    for person, since in list(served.items()):
        new = None
        if can_release and person not in known:
            new = since if continuous and since is not None else now
            if now - new >= 1500:
                db.execute("DELETE FROM served WHERE device=? AND person=?", (name, person))
                del served[person]
                continue
        if since != new:
            db.execute("UPDATE served SET absent_since=? WHERE device=? AND person=?", (new, name, person))

    if had_served and not served:
        db.execute("UPDATE devices SET held=0,empty_since=NULL WHERE id=?", (name,))
        return set()
    if not served:
        # Legacy latch or a manual opening without an identified visitor.
        since = device["empty_since"] if continuous else None
        if not can_release or any(f.reason == "permitted" for f in faces):
            since = None
        elif since is None:
            since = now
        elif now - since >= 1500:
            db.execute("UPDATE devices SET held=0,empty_since=NULL WHERE id=?", (name,))
            return set()
        db.execute("UPDATE devices SET empty_since=? WHERE id=?", (since, name))
        return None
    return set(served)


def evaluate(db, device, ticket, obs, body, session, faces, scores, started_at, digest, continuous):
    now = now_ms()
    name = device["id"]
    same_boot = device["boot"] == ticket.boot
    queued = device["manual_until"]
    db.execute("UPDATE devices SET last_seen=?,boot=?,manual_until=NULL WHERE id=?", (now, ticket.boot, name))
    deadline = ticket.sent + (2000 if device["simulated"] else CONFIRM_WINDOW_MS)
    if obs.reason in ("ai_unavailable", "invalid_jpeg") or now >= deadline:
        db.execute("UPDATE served SET absent_since=NULL WHERE device=?", (name,))
        db.execute("UPDATE devices SET empty_since=NULL WHERE id=?", (name,))
        return Decision("ERROR", "processing_timeout" if now >= deadline else obs.reason)
    if session:
        db.execute("UPDATE served SET absent_since=NULL WHERE device=? AND absent_since IS NOT NULL", (name,))
        reason = collect(db, session, obs, body)
        return Decision("DENIED", reason, session["person"] if obs.vector is not None else None)

    allowed = {f.person for f in faces if f.reason == "permitted"}
    guard = interlock(db, device, now)
    eligible = allowed
    if not device["simulated"] and device["held"]:
        served = served_people(db, device, obs, faces, guard, same_boot and continuous, now)
        eligible = allowed - served if served is not None else set()
        if eligible and guard == "single_pulse":
            guard = None

    if (queued and queued >= now and same_boot and obs.count <= 1 and obs.reason != "multiple_faces"
            and (continuous or device["simulated"])):
        if guard:
            return Decision("DENIED", guard)
        return Decision("GRANTED", "manual", actor=device["manual_actor"])
    if not allowed:
        if len(faces) == 1:
            return Decision("DENIED", faces[0].reason, faces[0].person, **scores)
        return Decision("DENIED", "no_authorized" if faces else obs.reason)

    previous = db.execute("SELECT * FROM events WHERE device=? ORDER BY id DESC LIMIT 1", (name,)).fetchone()
    # Re-signing a frozen JPEG does not produce a new observation.
    if db.execute("SELECT 1 FROM events WHERE device=? AND frame_digest=? AND time>=? LIMIT 1",
                  (name, digest, now - 60_000)).fetchone():
        return Decision("DENIED", "duplicate_frame", **scores)
    confirmed = set()
    if (continuous and previous and previous["boot"] == ticket.boot and previous["time"] >= started_at
            and previous["reason"] in ("confirm_face", "block_active", "cooldown")
            and previous["frame_digest"] and previous["sent_at"] is not None
            and 0 <= ticket.sent - previous["sent_at"] <= CONFIRM_WINDOW_MS
            and 0 <= now - previous["time"] <= CONFIRM_WINDOW_MS):
        confirmed = eligible.intersection(r[0] for r in db.execute(
            "SELECT person FROM event_faces WHERE event=? AND reason='permitted'", (previous["id"],)
        ))
    person = min(confirmed or eligible or allowed)
    if guard:
        if guard == "cooldown" and confirmed:
            remaining = rest_remaining(last_grant(db, device), device, now)
            return Decision("DENIED", guard, person, waiting=frozenset(confirmed),
                            remaining_ms=remaining, **scores)
        return Decision("DENIED", guard, person, **scores)
    if not confirmed:
        return Decision("DENIED", "confirm_face", person, **scores)
    return Decision("GRANTED", "authorized", person, **scores)


@router.post("/access/verify", response_class=PlainTextResponse)
def verify(request: Request, body: bytes = Depends(bounded_body)):
    state = request.app.state
    queued = monotonic()
    with state.verify_lock:
        request.scope["timing"]["lock_ms"] = round(1000*(monotonic()-queued), 1)
        return verify_frame(request, body, state)


def verify_frame(request, body, state):
    stats = request.scope["timing"]
    began = monotonic()
    # Commit the nonce reservation before releasing the writer. No model calls under BEGIN IMMEDIATE.
    with state.store.transaction() as db:
        auth = monotonic()
        device, ticket = authenticate(request, db, body)
        stats.update(request=ticket.request, auth_ms=round(1000*(monotonic()-auth), 1),
                     age_ms=now_ms()-ticket.sent, gap_ms=now_ms()-device["last_seen"] if device["last_seen"] else None)
        expire(db, now_ms())
        query = "SELECT * FROM enrollments WHERE device=?"
        params = (ticket.device,)
        initial = db.execute(query, params).fetchone()
        initial_version = revision(db)
        initial_epoch = state.enrollment_epoch.get(ticket.device, 0)
        latest = "SELECT id,boot,sent_at FROM events WHERE device=? ORDER BY id DESC LIMIT 1"
        previous = db.execute(latest, params).fetchone()
        if (previous and previous["boot"] == ticket.boot and previous["sent_at"] is not None
                and ticket.sent < previous["sent_at"]):
            state.continuity.pop(ticket.device, None)
            state.preview.pop(ticket.device, None)
            state.feedback.pop(ticket.device, None)
            db.execute("UPDATE devices SET manual_until=NULL WHERE id=?", params)
            return response_text(device["secret"], ticket, "ERROR", "processing_timeout",
                                 min(ticket.sent + WINDOW, now_ms() + COMMAND_TTL))
    observed = monotonic()
    stats["db_auth_ms"] = round(1000*(observed-began), 1)
    vision = state.vision
    timings = defaultdict(list) if log.isEnabledFor(logging.DEBUG) else None
    options = {"enrolling": initial is not None}
    if isinstance(vision, Vision):
        options.update(stream=ticket.device, thorough=bool(device["held"]), timings=timings)
    obs = vision.observe(body, **options)
    writing = monotonic()
    stats["ai_ms"] = round(1000*(writing-observed), 1)
    with state.store.transaction() as db:
        expire(db, now_ms())
        session = db.execute(query, params).fetchone()
        current = db.execute("SELECT * FROM devices WHERE id=?", params).fetchone()
        version = revision(db)
        if (not current or current["secret"] != device["secret"]
                or current["simulated"] != device["simulated"] or initial != session
                or initial_epoch != state.enrollment_epoch.get(ticket.device, 0)
                or version != initial_version or device["manual_until"] != current["manual_until"]
                or current["calibration"] != device["calibration"]
                or previous != db.execute(latest, params).fetchone()):
            state.continuity.pop(ticket.device, None)
            state.preview.pop(ticket.device, None)
            state.feedback.pop(ticket.device, None)
            return response_text(device["secret"], ticket, "ERROR", "context_changed",
                                 min(ticket.sent + WINDOW, now_ms() + COMMAND_TTL))
        device = current
        start = monotonic()
        faces, scores = ([], {}) if session else recognize(db, device, obs, state.gallery, version)
        digest = sha256(body).hexdigest() if any(f.reason == "permitted" for f in faces) else None
        log.debug("stages_ms=%s match_ms=%.1f", timings, (monotonic()-start)*1000)
        # This optional hint can only invalidate evidence, never authorize a grant.
        disabled = request.headers.get("X-Door-Output") == "disabled"
        prior = state.continuity.get(ticket.device)
        continuous = bool(prior and prior[0] == ticket.boot
                          and prior[3] == disabled
                          and 0 <= monotonic() - prior[2] <= CONFIRM_WINDOW_MS / 1000
                          and request.headers.get("X-Door-Previous", prior[1]) == prior[1])
        result = evaluate(db, device, ticket, obs, body, session, faces, scores, state.started_at, digest, continuous)
        result = keep_visit(state, db, device, ticket, result, continuous, session, disabled, version)
        if result.reason == "enrollment_complete":
            state.gallery.clear()
            state.continuity.clear()
            state.preview.clear()
        if disabled and (result.status == "GRANTED" or result.waiting):
            result = Decision("DENIED", "camera_only", result.person)
        expires = min(ticket.sent + WINDOW, now_ms() + COMMAND_TTL)
        if result.status == "GRANTED":
            expires = min(expires, ticket.sent + (2000 if device["simulated"] else CONFIRM_WINDOW_MS))
        if now_ms() >= expires:
            result = Decision("ERROR", "processing_timeout")
        if result.status == "GRANTED" and not device["simulated"]:
            db.execute("UPDATE devices SET held=1,empty_since=NULL WHERE id=?", (ticket.device,))
            db.executemany("INSERT OR REPLACE INTO served(device,person) VALUES(?,?)",
                           [(ticket.device, person) for person in
                            result.admitted | {f.person for f in faces if f.reason == "permitted"}])
        event = db.execute(
            """INSERT INTO events(device,boot,request,time,person,decision,reason,actor,score,runner_up,execution,candidate,profile,frame_digest,face_count,sent_at,gallery_revision)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ticket.device,
                ticket.boot,
                ticket.request,
                now_ms(),
                result.person,
                result.status,
                result.reason,
                result.actor,
                result.score,
                result.runner_up,
                "pending" if result.status == "GRANTED" else None,
                result.candidate,
                PROFILE,
                digest,
                obs.count,
                ticket.sent,
                version,
            ),
        ).lastrowid
        if faces:
            db.executemany(
                "INSERT INTO event_faces(event,position,person,reason) VALUES(?,?,?,?)",
                [(event, i, face.person, face.reason) for i, face in enumerate(faces)],
            )
        if session or result.status == "ERROR":
            state.visits.pop(ticket.device, None)
            state.continuity.pop(ticket.device, None)
        else:
            state.continuity[ticket.device] = (ticket.boot, ticket.request, monotonic(), disabled)
        reason = result.reason
        if not continuous and ticket.device in state.feedback:
            state.feedback[ticket.device].reset_wait()
        protocol = request.headers.get("X-Door-Feedback")
        if protocol in ("1", "2"):
            feedback = request.app.state.feedback.get(ticket.device)
            if not feedback or feedback.boot != ticket.boot:
                feedback = request.app.state.feedback[ticket.device] = Feedback(ticket.boot)
            cue, interval = feedback.frame(now_ms(), result, faces, session)
            if protocol == "2":
                # Absolute end, bound by the reply HMAC. This is audio only.
                end = 0
                if session and result.reason == "sample_collected":
                    interval = 1000  # Allow the visitor to change pose between accepted samples.
                if result.waiting:
                    end = rest_remaining(last_grant(db, device), device, 0)
                    if cue.startswith("tick"):
                        cue = "none"
                reason = f"{reason}|{cue}|{interval}|{end}"
            elif result.waiting and cue != "none":
                if result.remaining_ms < 200:
                    cue = "none"
                else:
                    expires = min(expires, now_ms() + result.remaining_ms)
            if protocol == "1":
                reason = f"{reason}|{cue}|{interval}"
        reply = response_text(device["secret"], ticket, result.status, reason, expires)
        if result.status != "ERROR":
            summary = dict(
                faces=[vars(f) for f in faces], count=obs.count, reason=result.reason,
                wait_ms=result.remaining_ms, waiting=sorted(result.waiting), admitted=sorted(result.admitted), camera_only=disabled,
                decision=result.status, enrolling=session is not None, request=ticket.request,
            )
            request.app.state.preview[ticket.device] = (now_ms(), body, obs.boxes, summary)
        else:
            state.transport[result.reason] += 1
            old = state.preview.get(ticket.device)
            if old:
                state.preview[ticket.device] = (*old[:3], dict(old[3], invalid=True))
    stats.update(db_decision_ms=round(1000*(monotonic()-writing), 1), result=result.reason)
    return reply


@router.post("/access/ack")
def ack(request: Request, body: bytes = Depends(bounded_body)):
    with request.app.state.store.transaction() as db:
        _, ticket = authenticate(request, db, body)
        try:
            target, state, ms = body.decode("ascii").split("\n")
            elapsed = int(ms)
            if not HEX.fullmatch(target) or state not in ("started", "stopped") or not 0 <= elapsed <= 60_000:
                raise ValueError()
        except (ValueError, UnicodeError):
            raise HTTPException(422, "Invalid acknowledgement")
        row = db.execute(
            "SELECT id,execution FROM events WHERE device=? AND boot=? AND request=? AND decision='GRANTED'",
            (ticket.device, ticket.boot, target),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Unknown grant")
        if row["execution"] != "stopped":
            db.execute(
                "UPDATE events SET execution=?,pulse_ms=?,stopped_at=? WHERE id=?",
                (state, elapsed if state == "stopped" else None, now_ms() if state == "stopped" else None, row["id"]),
            )
    return {"ok": True}


@router.get("/devices/{device}/preview")
def preview(device: str, request: Request, actor=Depends(current_admin)):
    from fastapi.responses import Response

    frame = request.app.state.preview.get(device)
    headers = {"Cache-Control": "no-store"}
    age = now_ms() - frame[0] if frame else -1
    if not frame or frame[3].get("invalid") or not 0 <= age < FRESH_MS:
        if 0 <= age < OFFLINE_MS:
            headers["X-Preview-Stale"] = "1"
        return Response(status_code=204, headers=headers)
    headers["ETag"] = '"' + frame[3]["request"] + '"'
    if request.headers.get("if-none-match") == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    headers["X-Preview-TTL"] = str(FRESH_MS - age)
    headers["X-Face-Boxes"] = json.dumps(frame[2])
    headers["X-Face-Results"] = json.dumps(frame[3])
    return Response(frame[1], media_type="image/jpeg", headers=headers)


class DeviceChoice(BaseModel):
    device: str


@router.post("/access/manual-unlock")
def manual(payload: DeviceChoice, request: Request, actor=Depends(current_admin)):
    with change(request) as db:
        now = now_ms()
        expire(db, now)
        row = db.execute("SELECT * FROM devices WHERE id=?", (payload.device,)).fetchone()
        if not row or not row["last_seen"] or not 0 <= now - row["last_seen"] < 3500:
            raise HTTPException(409, "Thiết bị chưa kết nối")
        snapshot = request.app.state.preview.get(payload.device)
        if snapshot and (snapshot[3].get("invalid") or not 0 <= now-snapshot[0] < FRESH_MS):
            raise HTTPException(409, "Cần ảnh mới từ thiết bị")
        if not snapshot and not row["simulated"]:
            raise HTTPException(409, "Cần ảnh mới từ thiết bị")
        if snapshot and snapshot[3].get("camera_only"):
            raise HTTPException(409, "Thiết bị đang ở chế độ chỉ camera")
        if db.execute("SELECT 1 FROM enrollments WHERE device=?", (payload.device,)).fetchone():
            raise HTTPException(409, "Thiết bị đang thu mẫu")
        if interlock(db, row, now) or (row["manual_until"] or 0) >= now or db.execute(
            "SELECT 1 FROM events WHERE device=? AND decision='GRANTED' AND time>?",
            (payload.device, now - 5000),
        ).fetchone():
            raise HTTPException(409, "Đã có lệnh mở gần đây")
        db.execute(
            "UPDATE devices SET manual_until=?,manual_actor=? WHERE id=?", (now + 5000, actor, payload.device)
        )
        audit(db, actor, "manual_request", payload.device)
    return {"queued": True}


@router.get("/devices/health")
def health(request: Request, actor=Depends(current_admin)):
    with request.app.state.store.transaction(False) as db:
        rows = db.execute(
            """SELECT d.id,d.simulated,d.last_seen,d.profile,d.threshold,d.margin,d.calibration,
            d.manual_until,e.person,e.target,e.expires,
            (SELECT COUNT(*) FROM drafts WHERE device=e.device) AS collected,
            d.held,d.boot FROM devices d LEFT JOIN enrollments e ON e.device=d.id AND e.expires>?
            ORDER BY simulated DESC""", (now_ms(),),
        )
        now = now_ms()
        version = revision(db)
        result = []
        for row in rows:
            last = last_grant(db, row)
            device = row["id"]
            snapshot = request.app.state.preview.get(device)
            now = now_ms()  # Read time after capturing the immutable frame tuple.
            age = now - snapshot[0] if snapshot else None
            contact = now - row["last_seen"] if row["last_seen"] else -1
            recent = snapshot and not snapshot[3].get("invalid") and 0 <= age < FRESH_MS
            link = "live" if recent else "slow" if 0 <= contact < OFFLINE_MS else "offline"
            summary = snapshot[3] if recent else {}
            result.append(dict(
                id=device, simulated=row["simulated"], last_seen=row["last_seen"], profile=row["profile"],
                person=row["person"], target=row["target"], collected=row["collected"],
                session_ms=max(0, (row["expires"] or 0) - now),
                grant_time=last["time"] if last else None, execution=last["execution"] if last else None,
                pulse_ms=last["pulse_ms"] if last else None, guard=interlock(db, row, now),
                rest_ms=rest_remaining(last, row, now) if last and last["execution"] == "stopped" else 0,
                link=link, frame_age_ms=age, online=bool(recent), camera_only=summary.get("camera_only"),
                transport_totals=dict(request.app.state.transport),
                waiting=summary.get("waiting", []), manual_pending=(row["manual_until"] or 0) > now,
                calibration_state=calibration_state(row, version),
            ))
        return result


@router.get("/access/events")
def events(
    request: Request, actor=Depends(current_admin), device: str | None = None,
    decision: str | None = None, reason: str | None = None, person: int | None = None,
    before: int | None = None, since: int | None = None, until: int | None = None,
    limit: int = Query(100, ge=1, le=100),
):
    clauses, args = [], []
    for predicate, value in (
        ("e.device=?", device), ("e.decision=?", decision), ("e.id<?", before),
        ("e.time>=?", since), ("e.time<?", until),
    ):
        if value is not None:
            clauses.append(predicate)
            args.append(value)
    if person is not None:
        clauses.append("(e.person=? OR EXISTS (SELECT 1 FROM event_faces f WHERE f.event=e.id AND f.person=?))")
        args.extend([person, person])
    if reason:
        owner = " AND f.person=?" if person is not None else ""
        clauses.append(
            f"(e.reason=? OR EXISTS (SELECT 1 FROM event_faces f WHERE f.event=e.id AND f.reason=?{owner}))"
        )
        args.extend([reason, reason])
        if person is not None:
            args.append(person)
    where = " AND ".join(clauses) or "1"
    with request.app.state.store.transaction(False) as db:
        page = {
            r["id"]: dict(r, faces=[])
            for r in db.execute(
                f"""SELECT e.*, p.name FROM events e LEFT JOIN people p ON p.id=e.person
                    WHERE {where} ORDER BY e.id DESC LIMIT ?""", (*args, limit)
            )
        }
        if page:
            slots = ",".join("?" for _ in page)
            for row in db.execute(
                f"""SELECT f.event, f.position, f.person, f.reason, p.name, p.code FROM event_faces f
                    LEFT JOIN people p ON p.id=f.person WHERE f.event IN ({slots})
                    ORDER BY f.event, f.position""", tuple(page)
            ):
                page[row["event"]]["faces"].append(dict(row))
        return list(page.values())
