import asyncio
import hmac
from starlette.requests import ClientDisconnect
import json
import logging
from collections import defaultdict
from threading import Lock
from time import monotonic
from hashlib import sha256
import sqlite3
import unicodedata
import numpy as np
from dataclasses import dataclass
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from .admin import change, current_admin
from .enrollment import collect, expire, progress as enrollment_progress
from .browser_enrollment import maybe_progress_auto, pause_testing, shadow_score, track_door_attempt
from .feedback import Feedback
from .protocol import (
    BENCH_REST, SIM_REST, PULSE, VERIFY, DEVICE, HEX, WINDOW, Ticket, response_text,
    COMMAND_TTL, CONFIRM_WINDOW_MS,
)
from .storage import audit, now_ms
from .vision import MAX_BYTES, PROFILE, Vision, rank_many, revision, calibration_state, session_scores

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")


def rate_limited_warning(state, key, message, *args, interval=10.0):
    """Log at most once per interval per key; count suppressed repeats."""
    slots = getattr(state, "slow_log", None)
    if slots is None:
        slots = state.slow_log = {}
    now = monotonic()
    last, suppressed = slots.get(key, (0.0, 0))
    if now - last < interval:
        slots[key] = (last, suppressed + 1)
        return False
    slots[key] = (now, 0)
    if suppressed:
        log.warning(message + " suppressed=%d", *args, suppressed)
    else:
        log.warning(message, *args)
    return True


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
    liveness_status: str | None = None
    liveness_score: float | None = None
    session_scores: list | None = None
    winning_session: int | None = None
    winning_label: str | None = None
    diagnostics: dict | None = None


@dataclass(frozen=True)
class Visit:
    grant: int
    people: frozenset[int]
    revision: int
    until: float


def apply_gate(result, gate):
    """Withhold/relabel a door result for an automatic shadow-test subject.

    The gate can only deny or relabel; it never grants. Manual admin opens
    and grants belonging to other people are untouched. After activation an
    authorized subject is not gated, so the normal confirm/interlock
    pipeline opens the door immediately.
    """
    if not gate or result.status == "ERROR" or result.reason == "manual":
        return result
    subjects = gate.get("persons") or {}
    if not subjects:
        return result
    target = None
    if result.waiting and result.waiting <= subjects.keys():
        target = min(result.waiting)
    elif (
        result.status == "GRANTED"
        and result.person in subjects
        and not (result.admitted - subjects.keys())
    ):
        target = result.person
    elif result.reason in (
        "confirm_face", "cooldown", "liveness_retry", "permission_denied",
    ) and result.person in subjects:
        target = result.person
    else:
        # A counted shadow frame is presumed to be the subject even when the
        # not-yet-applied sample makes the live result "unknown".
        for person, (reason, presumed) in subjects.items():
            if presumed and result.reason in ("unknown", "no_authorized") and result.person in (None, person):
                target = person
                break
    if target is None:
        return result
    return Decision(
        "DENIED", subjects[target][0], target,
        score=result.score, runner_up=result.runner_up, candidate=result.candidate,
        liveness_status=result.liveness_status, liveness_score=result.liveness_score,
        session_scores=result.session_scores, winning_session=result.winning_session,
        winning_label=result.winning_label, diagnostics=result.diagnostics,
    )


def keep_visit(state, db, device, ticket, result, continuous, session, disabled, version, liveness_mode="enforce", obs=None):
    """One successful verification buys one turn. Never store an executable command."""
    name = ticket.device
    prior = state.visits.pop(name, None)
    if disabled or pause_info(device) or session or not continuous:
        return result
    if result.status == "ERROR" and not (result.reason == "ai_unavailable" and liveness_mode != "enforce"):
        # In enforce mode an AI failure cancels the retained turn instead
        # of granting on a frame nobody could check. Observe keeps the
        # historical visual-loss behaviour.
        return result
    if liveness_mode == "enforce" and (
        result.liveness_status in ("spoof", "uncertain", "unavailable", "not_checked")
        or (obs is not None and getattr(obs, "reason", None) == "multiple_faces")
    ):
        # A photo/video, an unchecked frame or a second face appearing
        # during the countdown cancels the reopen; only no_face (visual
        # loss) keeps the approved countdown behaviour.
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
        return Decision("DENIED", "cooldown", min(people), waiting=people, remaining_ms=left,
                                liveness_status=result.liveness_status, liveness_score=result.liveness_score)
    if guard is None and not left:
        # Fresh signed exchange, including if the latest camera frame lost the face.
        return Decision("GRANTED", "authorized_wait", min(people), admitted=people,
                                liveness_status=result.liveness_status, liveness_score=result.liveness_score)
    return result


PAUSE_MODES = {"unlock", "recognition"}
PAUSE_MAX_MINUTES = 7 * 24 * 60

def pause_info(device, now=None):
    """Return active pause state; expired timed pauses are inactive."""
    now = now_ms() if now is None else now
    try:
        mode = device["pause_mode"]
        until = device["pause_until"]
        started = device["pause_started_at"]
        actor = device["pause_actor"]
    except (KeyError, IndexError, TypeError):
        return None
    if mode not in PAUSE_MODES or (until is not None and until <= now):
        return None
    return {"mode": mode, "started_at": started, "until": until, "actor": actor,
            "remaining_ms": max(0, until - now) if until is not None else None,
            "server_now": now}

def expire_pause(db, device, now=None):
    now = now_ms() if now is None else now
    try:
        mode, until = device["pause_mode"], device["pause_until"]
    except (KeyError, IndexError, TypeError):
        return None
    if mode in PAUSE_MODES and until is not None and until <= now:
        db.execute("UPDATE devices SET pause_mode=NULL,pause_started_at=NULL,pause_until=NULL,pause_actor=NULL,manual_until=NULL WHERE id=?", (device["id"],))
        audit(db, "system", "pause_expired", f"{device['id']}/{mode}")
        return None
    return pause_info(device, now)

SLOW_MS = 1500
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
    stats = request.scope.setdefault("timing", {})
    label = request.headers.get("x-request", "")
    if HEX.fullmatch(label):
        stats["request"] = label  # Correlation only. Do not trust headers before HMAC.
    start = last = monotonic()
    stall = chunks = 0
    try:
        async with asyncio.timeout(WINDOW / 1000):
            async for chunk in request.stream():
                if chunk:
                    now = monotonic()
                    stall = max(stall, now - last)
                    last = now
                    chunks += 1
                if len(data) + len(chunk) > limit:
                    raise HTTPException(413, "Nội dung vượt giới hạn")
                data.extend(chunk)
    except (ClientDisconnect, TimeoutError) as exc:
        reason = "client_disconnect" if isinstance(exc, ClientDisconnect) else "body_timeout"
        counts = request.app.state.transport
        counts[reason] += 1
        if counts[reason] == 1 or counts[reason] % 100 == 0:
            log.warning("%s count=%d path=%s received=%d elapsed_ms=%.1f request=%s",
                        reason, counts[reason], request.url.path, len(data), 1000*(monotonic()-start),
                        stats.get("request", "-"))
        raise HTTPException(499 if isinstance(exc, ClientDisconnect) else 408, reason,
                            headers={"Connection": "close"}) from None
    finally:
        end = monotonic()
        stats.update(body_ms=round(1000*(end-start), 1), size=len(data), chunks=chunks,
                     stall_ms=round(1000*max(stall, end-last), 1))
        request.scope["body_done"] = end
    if request.headers.get("content-length", str(len(data))) != str(len(data)):
        request.app.state.transport["length_mismatch"] += 1
        raise HTTPException(400, "length_mismatch")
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
    alternate_diag = None
    # A second alignment must independently pass both calibrated checks.
    # It cannot change identity, rescue ambiguity or supply a second frame.
    if calibrated and len(probes) == 1 and ranks and obs.scale_vector is not None:
        first = ranks[0]
        if (first.person_id is not None and threshold - 0.10 <= first.score < threshold
                and first.score - first.second_score >= margin):
            alt = rank_many(db, [obs.scale_vector], cache)[0]
            a, b = (np.frombuffer(v, dtype="<f4") for v in (probes[0].vector, obs.scale_vector))
            agreement = float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))
            alternate_diag = {"native_score": round(first.score, 4),
                              "alternate_score": round(alt.score, 4),
                              "alternate_runner_up": round(alt.second_score, 4),
                              "agreement": round(agreement, 4), "used": False}
            log.debug("near native=%.3f alternate=%.3f agreement=%.3f", first.score, alt.score, agreement)
            if (alt.person_id == first.person_id and alt.score >= threshold
                    and alt.score - alt.second_score >= margin and agreement >= max(0.8, threshold)):
                ranks = [alt]
                alternate_diag["used"] = True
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
    # Calibration consumes only a single-face frame's selected ranking.
    scores = {}
    if len(probes) == 1 and ranks:
        rank = ranks[0]
        per_session = session_scores(db, rank.person_id, probes[0].vector)
        diag = dict(getattr(obs, "diagnostics", None) or {})
        if alternate_diag:
            diag["alternate_alignment"] = alternate_diag
            diag["scale_diagnostics"] = getattr(obs, "scale_diagnostics", None)
        scores = dict(score=rank.score, runner_up=rank.second_score, candidate=rank.person_id,
                      session_scores=per_session or None,
                      winning_session=per_session[0]["session"] if per_session else None,
                      winning_label=per_session[0]["label"] if per_session else None,
                      diagnostics=diag or None)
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
        return "pulse_active"
    if last["execution"] != "stopped":
        # No blind retry after a lost ACK. A different boot still observes the
        # maximum command lifetime, pulse and off time of the previous boot.
        if last["boot"] == device["boot"] or age < COMMAND_TTL + PULSE + rest:
            return "awaiting_stop"
    elif not device["simulated"] and (last["pulse_ms"] or 0) > PULSE:
        return "pulse_overrun"
    if rest_remaining(last, device, now):
        return "cooldown"
    return None


def evaluate(db, device, ticket, obs, body, session, faces, scores, started_at, digest, continuous, liveness_mode="enforce"):
    now = now_ms()
    name = device["id"]
    same_boot = device["boot"] == ticket.boot
    queued = device["manual_until"]
    db.execute("UPDATE devices SET last_seen=?,boot=?,manual_until=NULL WHERE id=?", (now, ticket.boot, name))
    deadline = ticket.sent + (2000 if device["simulated"] else CONFIRM_WINDOW_MS)
    if obs.reason in ("ai_unavailable", "invalid_jpeg") or now >= deadline:
        db.execute("UPDATE devices SET empty_since=NULL WHERE id=?", (name,))
        return Decision("ERROR", "processing_timeout" if now >= deadline else obs.reason)
    if session:
        reason = collect(db, session, obs, body)
        return Decision("DENIED", reason, session["person"] if obs.vector is not None else None,
                        diagnostics=getattr(obs, "diagnostics", None))

    allowed = {f.person for f in faces if f.reason == "permitted"}
    pause = pause_info(device, now)
    if pause:
        reason = "paused_unlock" if pause["mode"] == "unlock" else "paused_recognition"
        person = min(allowed) if allowed else (faces[0].person if len(faces) == 1 else None)
        return Decision("DENIED", reason, person, **scores)
    guard = interlock(db, device, now)
    if (queued and queued >= now and same_boot and obs.count <= 1 and obs.reason != "multiple_faces"
            and (continuous or device["simulated"])):
        if guard:
            return Decision("DENIED", guard)
        return Decision("GRANTED", "manual", actor=device["manual_actor"])
    live = getattr(obs, "liveness", None)
    if live is not None:
        scores = dict(scores, liveness_status=live.status, liveness_score=live.score)
    if allowed and liveness_mode == "enforce" and live is None:
        # Multi-face frames do not run liveness in Vision.observe. Enforce
        # must not become weaker merely because a second face is present.
        return Decision("DENIED", "liveness_retry", min(allowed), **scores)
    if allowed and live is not None and liveness_mode == "enforce" and live.status != "live":
        # Fail closed: spoof/uncertain ask for the next frame, and an
        # unavailable/not_checked model never unlocks either. Every
        # following frame is re-evaluated, so a real person is not locked
        # out by one low reading; an admin can still open manually.
        if live.status in ("unavailable", "not_checked"):
            log.warning("liveness %s in enforce mode, failing closed: %s", live.status, live.reason)
        return Decision("DENIED", "liveness_retry", min(allowed), **scores)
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
            and previous["reason"] in ("confirm_face", "pulse_active", "cooldown", "liveness_retry")
            and (liveness_mode != "enforce" or previous["liveness_status"] == "live")
            and previous["frame_digest"] and previous["sent_at"] is not None
            and 0 <= ticket.sent - previous["sent_at"] <= CONFIRM_WINDOW_MS
            and 0 <= now - previous["time"] <= CONFIRM_WINDOW_MS):
        confirmed = allowed.intersection(r[0] for r in db.execute(
            "SELECT person FROM event_faces WHERE event=? AND reason='permitted'", (previous["id"],)
        ))
    person = min(confirmed or allowed)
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
    request.scope["timing"]["dispatch_ms"] = round(1000*(queued-request.scope["body_done"]), 1)
    state.door_waiting = getattr(state, "door_waiting", 0) + 1
    try:
        state.verify_lock.acquire()
    finally:
        state.door_waiting -= 1
    try:
        request.scope["timing"]["lock_ms"] = round(1000*(monotonic()-queued), 1)
        return verify_frame(request, body, state)
    finally:
        state.verify_lock.release()


def verify_frame(request, body, state):
    stats = request.scope["timing"]
    began = monotonic()
    # Commit the nonce reservation before releasing the writer. No model calls under BEGIN IMMEDIATE.
    with state.store.transaction() as db:
        auth = monotonic()
        stats["db_open_ms"] = round(1000*(auth-began), 1)
        device, ticket = authenticate(request, db, body)
        stats.update(request=ticket.request, auth_ms=round(1000*(monotonic()-auth), 1),
                     age_ms=now_ms()-ticket.sent, gap_ms=now_ms()-device["last_seen"] if device["last_seen"] else None)
        expire(db, now_ms())
        initial_pause = expire_pause(db, device)
        if initial_pause and initial_pause["mode"] == "recognition":
            db.execute("DELETE FROM enrollments WHERE device=?", (ticket.device,))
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
    # Stage timings are cheap counters; always collect them so a slow frame
    # can be attributed (decode/detect/embedding/liveness) without enabling
    # full DEBUG logging in production.
    timings = defaultdict(list)
    options = {"enrolling": initial is not None}
    if isinstance(vision, Vision):
        options.update(stream=ticket.device, timings=timings)
    if initial_pause and initial_pause["mode"] == "recognition":
        from types import SimpleNamespace
        obs = SimpleNamespace(reason="paused_recognition", vector=None, probes=(), count=0, boxes=[], liveness=None, scale_vector=None)
    else:
        obs = vision.observe(body, **options)
    writing = monotonic()
    stats["ai_ms"] = round(1000*(writing-observed), 1)
    stats["stages_ms"] = {k: [round(v, 1) for v in values] for k, values in timings.items()}
    if stats["ai_ms"] > 800:
        rate_limited_warning(state, "slow_frame",
                             "slow_frame ai_ms=%.1f stages_ms=%s reason=%s body_ms=%s stall_ms=%s dispatch_ms=%s lock_ms=%s db_auth_ms=%s",
                             stats["ai_ms"], stats["stages_ms"], obs.reason,
                             stats.get("body_ms"), stats.get("stall_ms"),
                             stats.get("dispatch_ms"), stats.get("lock_ms"), stats.get("db_auth_ms"))
    with state.store.transaction() as db:
        stats["db_reopen_ms"] = round(1000*(monotonic()-writing), 1)
        expire(db, now_ms())
        session = db.execute(query, params).fetchone()
        current = db.execute("SELECT * FROM devices WHERE id=?", params).fetchone()
        version = revision(db)
        if (not current or current["secret"] != device["secret"]
                or current["simulated"] != device["simulated"] or initial != session
                or initial_epoch != state.enrollment_epoch.get(ticket.device, 0)
                or version != initial_version or device["manual_until"] != current["manual_until"]
                or current["calibration"] != device["calibration"]
                or (lambda a,b: (a or {}).get("mode") != (b or {}).get("mode") or (a or {}).get("until") != (b or {}).get("until") or (a or {}).get("started_at") != (b or {}).get("started_at"))(pause_info(current), initial_pause)
                or previous != db.execute(latest, params).fetchone()):
            state.continuity.pop(ticket.device, None)
            state.preview.pop(ticket.device, None)
            state.feedback.pop(ticket.device, None)
            return response_text(device["secret"], ticket, "ERROR", "context_changed",
                                 min(ticket.sent + WINDOW, now_ms() + COMMAND_TTL))
        device = current
        expire_pause(db, device)
        device = db.execute("SELECT * FROM devices WHERE id=?", params).fetchone()
        start = monotonic()
        faces, scores = ([], {}) if session or (pause_info(device) or {}).get("mode") == "recognition" else recognize(db, device, obs, state.gallery, version)
        stats["recognize_ms"] = round(1000*(monotonic()-start), 1)
        gate = shadow_score(db, device, obs, door_enrolling=bool(session))
        digest = sha256(body).hexdigest() if any(f.reason == "permitted" for f in faces) else None
        log.debug("stages_ms=%s match_ms=%.1f", timings, (monotonic()-start)*1000)
        # This optional hint can only invalidate evidence, never authorize a grant.
        disabled = request.headers.get("X-Door-Output") == "disabled"
        prior = state.continuity.get(ticket.device)
        continuous = bool(prior and prior[0] == ticket.boot
                          and prior[3] == disabled
                          and 0 <= monotonic() - prior[2] <= CONFIRM_WINDOW_MS / 1000
                          and request.headers.get("X-Door-Previous", prior[1]) == prior[1])
        result = evaluate(db, device, ticket, obs, body, session, faces, scores, state.started_at, digest, continuous,
                          getattr(getattr(state, "liveness", None), "mode", "enforce"))
        result = keep_visit(state, db, device, ticket, result, continuous, session, disabled, version,
                            getattr(getattr(state, "liveness", None), "mode", "enforce"), obs)
        if gate and gate.get("activated"):
            state.gallery.clear()
            state.continuity.pop(ticket.device, None)
            state.preview.pop(ticket.device, None)
            state.feedback.pop(ticket.device, None)
            state.visits.pop(ticket.device, None)
        result = apply_gate(result, gate)
        stats["evaluate_ms"] = round(1000*(monotonic()-start)-stats["recognize_ms"], 1)
        if result.reason == "enrollment_complete":
            state.gallery.clear()
            state.continuity.clear()
            state.preview.clear()
        # Phone-cycle confirmation/failure from this real door visit; the
        # tracker never grants, it only records after the decision above.
        track_door_attempt(db, device, obs, result, faces, session, disabled)
        if disabled and (result.status == "GRANTED" or result.waiting):
            result = Decision("DENIED", "camera_only", result.person,
                                  score=result.score, runner_up=result.runner_up,
                                  candidate=result.candidate,
                                  liveness_status=result.liveness_status, liveness_score=result.liveness_score,
                                  session_scores=result.session_scores,
                                  winning_session=result.winning_session,
                                  winning_label=result.winning_label,
                                  diagnostics=result.diagnostics)
        expires = min(ticket.sent + WINDOW, now_ms() + COMMAND_TTL)
        if result.status == "GRANTED":
            expires = min(expires, ticket.sent + (2000 if device["simulated"] else CONFIRM_WINDOW_MS))
        if now_ms() >= expires:
            result = Decision("ERROR", "processing_timeout")
        commit_started = monotonic()
        # Snapshot identity onto history so deleting the person later keeps
        # the door log readable (samples/permission are still removed).
        snapshot_ids = {result.person} | {f.person for f in faces}
        snapshots = {
            r["id"]: (r["name"], r["code"])
            for r in db.execute(
                "SELECT id,name,code FROM people WHERE id IN (%s)"
                % ",".join("?" for _ in snapshot_ids if _),
                tuple(i for i in snapshot_ids if i),
            )
        } if any(snapshot_ids) else {}
        person_name, person_code = snapshots.get(result.person, (None, None))
        event = db.execute(
            """INSERT INTO events(device,boot,request,time,person,decision,reason,actor,score,runner_up,execution,candidate,profile,frame_digest,face_count,sent_at,gallery_revision,liveness_status,liveness_score,liveness_mode,person_name,person_code,person_history_id,session_scores,winning_session,winning_label,diagnostics)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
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
                result.liveness_status,
                result.liveness_score,
                getattr(getattr(state, "liveness", None), "mode", None),
                person_name,
                person_code,
                result.person,
                json.dumps(result.session_scores) if result.session_scores else None,
                result.winning_session,
                result.winning_label,
                json.dumps(result.diagnostics) if result.diagnostics else None,
            ),
        ).lastrowid
        if faces:
            db.executemany(
                "INSERT INTO event_faces(event,position,person,reason,person_name,person_code,person_history_id) VALUES(?,?,?,?,?,?,?)",
                [
                    (
                        event, i, face.person, face.reason,
                        *snapshots.get(face.person, (None, None)),
                        face.person,
                    )
                    for i, face in enumerate(faces)
                ],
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
            if result.liveness_status is not None:
                log.info("liveness device=%s mode=%s status=%s score=%s decision=%s reason=%s",
                         ticket.device, getattr(getattr(state, "liveness", None), "mode", None),
                         result.liveness_status,
                         None if result.liveness_score is None else round(result.liveness_score, 4),
                         result.status, result.reason)
            summary = dict(
                faces=[vars(f) for f in faces], count=obs.count, reason=result.reason,
                score=result.score, runner_up=result.runner_up,
                candidate=result.candidate, session_scores=result.session_scores,
                diagnostics=result.diagnostics,
                winning_session=result.winning_session, winning_label=result.winning_label,
                threshold=max(0.72, device["threshold"] or 0.72),
                margin=device["margin"] or 0.06, frame_at=now_ms(),
                liveness_status=result.liveness_status, liveness_score=result.liveness_score,
                liveness_mode=getattr(getattr(state, "liveness", None), "mode", None),
                wait_ms=result.remaining_ms, waiting=sorted(result.waiting), admitted=sorted(result.admitted), camera_only=disabled,
                decision=result.status, enrolling=session is not None, request=ticket.request, pause=pause_info(device),
                enroll_progress=enrollment_progress(db,ticket.device) if session else None,
            )
            request.app.state.preview[ticket.device] = (now_ms(), body, obs.boxes, summary)
        else:
            state.transport[result.reason] += 1
            old = state.preview.get(ticket.device)
            if old:
                state.preview[ticket.device] = (*old[:3], dict(old[3], invalid=True))
        stats["commit_ms"] = round(1000*(monotonic()-commit_started), 1)
    stats.update(db_decision_ms=round(1000*(monotonic()-writing), 1), result=result.reason)
    total_ms = sum(stats.get(k) or 0 for k in
                   ("body_ms", "dispatch_ms", "lock_ms", "db_auth_ms", "ai_ms", "db_decision_ms"))
    stats["total_ms"] = round(total_ms, 1)
    if total_ms > 800 or result.reason == "processing_timeout":
        rate_limited_warning(
            state, "slow_verify",
            "slow_verify total_ms=%.1f body_ms=%s stall_ms=%s dispatch_ms=%s lock_ms=%s "
            "db_auth_ms=%s ai_ms=%s stages_ms=%s db_reopen_ms=%s recognize_ms=%s "
            "evaluate_ms=%s commit_ms=%s db_decision_ms=%s age_ms=%s gap_ms=%s result=%s",
            stats["total_ms"], stats.get("body_ms"), stats.get("stall_ms"),
            stats.get("dispatch_ms"), stats.get("lock_ms"), stats.get("db_auth_ms"),
            stats.get("ai_ms"), stats.get("stages_ms"), stats.get("db_reopen_ms"),
            stats.get("recognize_ms"), stats.get("evaluate_ms"), stats.get("commit_ms"),
            stats.get("db_decision_ms"), stats.get("age_ms"), stats.get("gap_ms"), result.reason)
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
        if pause_info(row, now):
            raise HTTPException(409, "Cửa đang tạm tắt, không mở thủ công")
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


class PauseChoice(BaseModel):
    mode: str
    duration_value: int | None = None
    unit: str | None = None
    until_reenabled: bool = False

@router.post("/devices/{device}/pause")
def set_pause(device: str, payload: PauseChoice, request: Request, actor=Depends(current_admin)):
    if payload.mode not in PAUSE_MODES:
        raise HTTPException(422, "Chế độ tạm tắt không hợp lệ")
    if payload.until_reenabled:
        if payload.duration_value is not None or payload.unit is not None:
            raise HTTPException(422, "Chỉ chọn thời lượng hoặc đến khi mở lại")
        until = None
    else:
        if isinstance(payload.duration_value, bool) or not isinstance(payload.duration_value, int) or payload.duration_value <= 0:
            raise HTTPException(422, "Thời lượng phải là số nguyên dương")
        if payload.unit not in ("minute", "hour"):
            raise HTTPException(422, "Đơn vị phải là phút hoặc giờ")
        minutes = payload.duration_value * (60 if payload.unit == "hour" else 1)
        if minutes > PAUSE_MAX_MINUTES:
            raise HTTPException(422, "Thời lượng tối đa 7 ngày; lâu hơn hãy chọn đến khi mở lại")
        until = now_ms() + minutes * 60_000
    with change(request) as db:
        row = db.execute("SELECT * FROM devices WHERE id=?", (device,)).fetchone()
        if not row:
            raise HTTPException(404, "Không tìm thấy thiết bị")
        now = now_ms()
        if until is not None:
            # Recompute from transaction time so validation delay cannot shorten pause.
            minutes = payload.duration_value * (60 if payload.unit == "hour" else 1)
            until = now + minutes * 60_000
        db.execute("UPDATE devices SET pause_mode=?,pause_started_at=?,pause_until=?,pause_actor=?,manual_until=NULL,manual_actor=NULL WHERE id=?",
                   (payload.mode, now, until, actor, device))
        if payload.mode == "recognition":
            db.execute("DELETE FROM enrollments WHERE device=?", (device,))
            epochs = request.app.state.enrollment_epoch
            epochs[device] = epochs.get(device, 0) + 1
        request.app.state.visits.pop(device, None)
        request.app.state.continuity.pop(device, None)
        request.app.state.feedback.pop(device, None)
        if payload.mode == "recognition":
            db.execute("DELETE FROM browser_enrollments WHERE device=?", (device,))
            pause_testing(db, device)
        audit(db, actor, "pause_set", f"{device}/{payload.mode}/{'until_reenabled' if until is None else until}")
        row = db.execute("SELECT * FROM devices WHERE id=?", (device,)).fetchone()
        return {"pause": pause_info(row, now)}

@router.delete("/devices/{device}/pause")
def clear_pause(device: str, request: Request, actor=Depends(current_admin)):
    with change(request) as db:
        row = db.execute("SELECT * FROM devices WHERE id=?", (device,)).fetchone()
        if not row:
            raise HTTPException(404, "Không tìm thấy thiết bị")
        old = pause_info(row)
        db.execute("UPDATE devices SET pause_mode=NULL,pause_started_at=NULL,pause_until=NULL,pause_actor=NULL,manual_until=NULL,manual_actor=NULL WHERE id=?", (device,))
        request.app.state.visits.pop(device, None)
        request.app.state.continuity.pop(device, None)
        request.app.state.feedback.pop(device, None)
        if old:
            audit(db, actor, "pause_cleared", f"{device}/{old['mode']}")
        # Re-enabling recognition resumes an interrupted automatic test;
        # re-enabling unlock lets a passing authorized subject open normally.
        progress = maybe_progress_auto(db, device=device)
        if progress["activated"]:
            request.app.state.gallery.clear()
            request.app.state.preview.pop(device, None)
    return {"pause": None}

@router.get("/devices/health")
def health(request: Request, actor=Depends(current_admin)):
    with request.app.state.store.transaction(False) as db:
        rows = db.execute(
            """SELECT d.id,d.simulated,d.last_seen,d.profile,d.threshold,d.margin,d.calibration,
            d.manual_until,d.pause_mode,d.pause_started_at,d.pause_until,d.pause_actor,e.person,e.target,e.expires,e.label AS enroll_label,e.mode AS enroll_mode,e.started_at,
            (SELECT COUNT(*) FROM drafts WHERE device=e.device) AS collected,
            d.boot FROM devices d LEFT JOIN enrollments e ON e.device=d.id AND e.expires>?
            ORDER BY simulated ASC, last_seen DESC""", (now_ms(),),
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
            # last_seen is updated for every authenticated frame, including
            # no_face frames. It is the heartbeat: a missing/stale preview
            # must not report the camera offline while frames still arrive.
            heartbeat = 0 <= contact < FRESH_MS
            if recent:
                link = "live" if age < SLOW_MS else "slow"
            elif heartbeat:
                link = "live"
            else:
                link = "slow" if 0 <= contact < OFFLINE_MS else "offline"
            summary = snapshot[3] if recent else {}
            guard = interlock(db, row, now)
            awaiting_ms = max(0, now - last["time"] - PULSE) if guard == "awaiting_stop" and last else 0
            result.append(dict(
                id=device, simulated=row["simulated"], last_seen=row["last_seen"], profile=row["profile"],
                person=row["person"], target=row["target"], collected=row["collected"],
                enroll_label=row["enroll_label"], enroll_mode=row["enroll_mode"],
                enroll_progress=enrollment_progress(db,device) if row["person"] else None,
                session_ms=max(0, (row["expires"] or 0) - now),
                grant_time=last["time"] if last else None, execution=last["execution"] if last else None,
                pulse_ms=last["pulse_ms"] if last else None, guard=guard, awaiting_ms=awaiting_ms,
                rest_ms=rest_remaining(last, row, now) if last and last["execution"] == "stopped" else 0,
                link=link, frame_age_ms=age, online=bool(recent or heartbeat), contact_age_ms=contact if contact >= 0 else None, camera_only=summary.get("camera_only"),
                transport_totals=dict(request.app.state.transport),
                waiting=summary.get("waiting", []), manual_pending=(row["manual_until"] or 0) > now, pause=pause_info(row, now), server_now=now,
                calibration_state=calibration_state(row, version),
                liveness=(request.app.state.liveness.status()
                          if getattr(request.app.state, "liveness", None) else None),
            ))
        return result


INTERMEDIATE_REASONS = {"paused_recognition","shadow_testing","auto_activated","auto_activated_hold","approved_blocked","confirm_face","pulse_active","awaiting_stop","cooldown","block_active","single_pulse","wait_until_clear","authorized_wait","duplicate_frame","context_changed","sample_collected","duplicate_sample","no_face"}
def _norm(text):
    return "".join(c for c in unicodedata.normalize("NFD", text or "") if unicodedata.category(c) != "Mn").replace("đ","d").replace("Đ","D").lower()
def _visit_event_rows(db, device=None, since=None, until=None, after_id=None):
    clauses=["e.reason NOT IN ('paused_recognition','no_face','duplicate_frame','sample_collected','duplicate_sample','context_changed')"]
    args=[]
    for pred,val in (("e.device=?",device),("e.time>=?",since),("e.time<?",until),("e.id>?",after_id)):
        if val is not None:
            clauses.append(pred)
            args.append(val)
    rows=[dict(r,faces=[]) for r in db.execute(f"SELECT e.*,COALESCE(e.person_name,p.name) AS name,COALESCE(e.person_code,p.code) AS code FROM events e LEFT JOIN people p ON p.id=e.person WHERE {' AND '.join(clauses)} ORDER BY e.id",args)]
    by={r['id']:r for r in rows}
    if by:
        ids=list(by)
        for i in range(0,len(ids),500):
            chunk=ids[i:i+500]
            slots=','.join('?'*len(chunk))
            for r in db.execute(f"SELECT f.event,f.position,f.person,f.person_history_id,f.reason,COALESCE(f.person_name,p.name) AS name,COALESCE(f.person_code,p.code) AS code FROM event_faces f LEFT JOIN people p ON p.id=f.person WHERE f.event IN ({slots}) ORDER BY f.event,f.position",chunk):
                by[r['event']]['faces'].append(dict(r))
    return rows
def _group_visits(rows, person=None):
    visits=[]
    cur=None
    def identity(row):
        return row.get('person') or row.get('person_history_id')
    def signature(e):
        people=tuple(sorted({identity(f) for f in e['faces'] if identity(f)} | ({identity(e)} if identity(e) else set())))
        return (e['device'],e['boot'],people, 'manual' if e['reason']=='manual' else '')
    def finish():
        nonlocal cur
        if not cur:
            return
        items=cur['items']
        grants=[e for e in items if e['decision']=='GRANTED']
        terminal=[e for e in items if e['reason'] not in INTERMEDIATE_REASONS and e['decision']!='GRANTED']
        awaiting=[e for e in items if e['reason']=='awaiting_stop']
        awaiting_fault=bool(awaiting and awaiting[-1]['time']-awaiting[0]['time']>15000)
        if grants:
            outcome='success'
        elif terminal or awaiting_fault:
            outcome='failed'
        else:
            cur=None
            return
        rep=grants[0] if grants else terminal[-1] if terminal else awaiting[-1]
        people={}
        for e in items:
            if identity(e):
                people[identity(e)]={'id':identity(e),'name':e.get('name'),'code':e.get('code'),'deleted':e.get('person') is None}
            for f in e['faces']:
                if identity(f):
                    people[identity(f)]={'id':identity(f),'name':f.get('name'),'code':f.get('code'),'deleted':f.get('person') is None}
        reasons_all={e['reason'] for e in items}|{f['reason'] for e in items for f in e['faces']}
        cause=('manual' if rep['reason']=='manual' else 'success' if outcome=='success' else
               'technical' if any(e['decision']=='ERROR' for e in items) or awaiting_fault or reasons_all & {'pulse_overrun','ai_unavailable','calibration_required','processing_timeout'} else
               'paused' if reasons_all & {'paused_unlock','paused_recognition'} else 'unknown' if 'unknown' in reasons_all else 'permission' if 'permission_denied' in reasons_all else
               'liveness' if 'liveness_retry' in reasons_all else
               'quality' if reasons_all & {'small','blurry','edge','dark','overexposed','low_detail','ambiguous','multiple_faces'} else 'waiting')
        # Tailgating needs a second face in the same frame as an admitted
        # person. Unknown frames of the same person across the visit (pose
        # or light flicker) must not raise the warning.
        tailgating=bool(outcome=='success' and rep['reason']!='manual' and any(
            len(e['faces'])>=2
            and any(f['reason'] in ('unknown','permission_denied') for f in e['faces'])
            and any(f['reason']=='permitted' or (identity(rep) and identity(f)==identity(rep)) for f in e['faces'])
            for e in items))
        visits.append({**rep,'outcome':outcome,'cause':cause,'tailgating':tailgating,'visit_start':items[0]['time'],'visit_end':items[-1]['time'],'frame_count':len(items),'people':list(people.values()),'manual':rep['reason']=='manual'})
        cur=None
    for e in rows:
        sig=signature(e)
        duplicate_grant=bool(cur and cur.get('closed') and e['decision']=='GRANTED' and sig==cur['sig'] and e['time']-cur['last']<=1000)
        awaiting_chain=bool(cur and sig==cur['sig'] and e['reason']=='awaiting_stop' and cur['items'][-1]['reason']=='awaiting_stop')
        if cur and not duplicate_grant and not awaiting_chain and (sig!=cur['sig'] or e['time']-cur['last']>4000 or cur.get('closed')):
            finish()
        if not cur:
            cur={'sig':sig,'items':[],'last':e['time'],'closed':False}
        cur['items'].append(e)
        cur['last']=e['time']
        if e['decision']=='GRANTED':
            cur['closed']=True
    finish()
    if person is not None:
        visits=[v for v in visits if any(p['id']==person for p in v['people'])]
    return visits

def _history_visits(state, store, device, since, until, person):
    """Return (event_row_count, visits), caching only the unbounded device poll.

    The demo history poll repeatedly fetched every filtered event and face
    (about 18k rows) even though events are append-only.  Keep those rows for
    one device and fetch only ids after the cached tail; grouping still runs
    through the exact legacy _group_visits path, so totals, search, sorting,
    pagination, person drill-down and tailgating semantics do not change.

    Two kinds of old-row mutation are handled explicitly:
    * ACK updates execution/pulse_ms/stopped_at on an existing grant, so
      grant execution fields are refreshed on every cached poll.
    * Admin rename/delete changes people (delete detaches event people,
      keeping name/code snapshots);
      the people snapshot plus audit head therefore force a full rebuild.
    Time-window queries bypass the cache and keep their legacy semantics.
    """
    if device is None or since is not None or until is not None:
        with store.transaction(False) as db:
            rows = _visit_event_rows(db, device, since, until)
        return len(rows), _group_visits(rows, person)

    lock = getattr(state, "history_cache_lock", None)
    if lock is None:
        lock = state.history_cache_lock = Lock()
    with lock:
        with store.transaction(False) as db:
            people = tuple(
                (r["id"], r["name"], r["code"])
                for r in db.execute("SELECT id,name,code FROM people ORDER BY id")
            )
            audit_head = db.execute(
                "SELECT COALESCE(MAX(id),0) FROM audit"
            ).fetchone()[0]
            cache = getattr(state, "history_cache", None)
            # Cursor is the newest scanned event id, including reasons the
            # history query filters out; otherwise a long no_face tail would
            # be rescanned on every poll.
            scanned_id = db.execute(
                "SELECT COALESCE(MAX(id),0) FROM events WHERE device=?", (device,)
            ).fetchone()[0]
            if (
                not cache
                or cache["device"] != device
                or cache["people"] != people
                or cache["audit_head"] != audit_head
            ):
                rows = _visit_event_rows(db, device)
                cache = {
                    "device": device,
                    "people": people,
                    "audit_head": audit_head,
                    "rows": rows,
                    "by_id": {r["id"]: r for r in rows},
                    "last_id": scanned_id,
                }
                state.history_cache = cache
            else:
                fresh = _visit_event_rows(db, device, after_id=cache["last_id"])
                for row in fresh:
                    cache["rows"].append(row)
                    cache["by_id"][row["id"]] = row
                cache["last_id"] = scanned_id
                # ACK is the only in-app update to an existing event row.
                for grant in db.execute(
                    "SELECT id,execution,pulse_ms,stopped_at FROM events "
                    "WHERE device=? AND decision='GRANTED'",
                    (device,),
                ):
                    cached = cache["by_id"].get(grant["id"])
                    if cached is not None:
                        cached["execution"] = grant["execution"]
                        cached["pulse_ms"] = grant["pulse_ms"]
                        cached["stopped_at"] = grant["stopped_at"]
            rows = cache["rows"]
        # Group while holding the cache lock: a concurrent poll must not
        # append rows or refresh ACK fields underneath this grouping pass.
        # The verify writer uses a different lock and WAL, so it is not held.
        return len(rows), _group_visits(rows, person)


@router.get("/access/visits")
def visits(request: Request, actor=Depends(current_admin), device: str|None=None, category: str="all", q: str|None=None, sort: str="time_desc", offset: int=Query(0,ge=0), limit: int=Query(25,ge=1,le=100), since: int|None=None, until: int|None=None, person: int|None=None):
    if category not in ("all","failed","success"):
        raise HTTPException(422,"Danh mục lịch sử không hợp lệ")
    if sort not in ("time_desc","time_asc","name","result"):
        raise HTTPException(422,"Cách sắp xếp lịch sử không hợp lệ")
    # _history_visits holds its read transaction only while fetching;
    # grouping/filtering/counting/paging cannot block the verify writer.
    history_started=monotonic()
    event_row_count, allv=_history_visits(
        request.app.state, request.app.state.store, device, since, until, person)
    history_ms=round(1000*(monotonic()-history_started),1)
    if history_ms > 500:
        rate_limited_warning(request.app.state, "slow_history",
                             "slow_history rows=%d visits=%d total_ms=%.1f",
                             event_row_count, len(allv), history_ms)
    if q:
        nq=' '.join(_norm(q.strip()).split())
        aliases={'tam tat':'paused','paused':'paused','nguoi la':'unknown','stranger':'unknown','unknown':'unknown','chua co quyen':'permission','permission':'permission','loi ky thuat':'technical','technical':'technical','mo thu':'manual','manual':'manual','thanh cong':'success'}
        if nq in aliases:
            allv=[v for v in allv if v.get('cause')==aliases[nq] or (aliases[nq]=='unknown' and v.get('tailgating'))]
        else:
            matched=[v for v in allv if any(nq in _norm(p.get('name')) or nq==_norm(p.get('code')) for p in v['people'])]
            # Person search never falls back to reason text and never mixes stranger-only visits.
            allv=matched
    counts={"all":len(allv),"success":sum(v['outcome']=='success' for v in allv),"failed":sum(v['outcome']=='failed' for v in allv)}
    opens={}
    manual_opens=0
    for v in allv:
        if v['outcome']!='success':
            continue
        if v['manual']:
            manual_opens+=1
            continue
        for p in v['people']:
            # Only count admitted/grant person when known; fallback people in visit.
            rep_person = v.get('person') or v.get('person_history_id')
            if rep_person and p['id']!=rep_person:
                continue
            o=opens.setdefault(p['id'],{**p,'person':p['id'],'count':0})
            o['count']+=1
    rows=[v for v in allv if category=='all' or v['outcome']==category]
    if sort=='time_desc':
        rows.sort(key=lambda v:v['id'],reverse=True)
    elif sort=='time_asc':
        rows.sort(key=lambda v:v['id'])
    elif sort=='name':
        rows.sort(key=lambda v:(_norm(v['people'][0]['name']) if v['people'] else 'zzz',-v['id']))
    else:
        rows.sort(key=lambda v:(v['outcome']!='success',-v['id']))
    return {"rows":rows[offset:offset+limit],"total":len(rows),"counts":counts,"opens_by_person":sorted(opens.values(),key=lambda o:-o['count']),"manual_opens":manual_opens,"offset":offset,"limit":limit,"since":since,"until":until,"event_rows":event_row_count,"history_ms":history_ms}

@router.get("/access/events")
def events(
    request: Request, actor=Depends(current_admin), device: str | None = None,
    decision: str | None = None, reason: str | None = None, person: int | None = None,
    category: str | None = None, q: str | None = None, sort: str = "time_desc",
    before: int | None = None, offset: int = Query(0, ge=0),
    since: int | None = None, until: int | None = None,
    limit: int = Query(100, ge=1, le=100),
):
    clauses, args = [], []
    if reason != "no_face":
        clauses.append("e.reason NOT IN ('no_face','duplicate_frame','sample_collected','duplicate_sample','context_changed')")
    for predicate, value in (
        ("e.device=?", device), ("e.decision=?", decision), ("e.id<?", before),
        ("e.time>=?", since), ("e.time<?", until),
    ):
        if value is not None:
            clauses.append(predicate)
            args.append(value)
    if person is not None:
        clauses.append("(e.person=? OR e.person_history_id=? OR EXISTS (SELECT 1 FROM event_faces f WHERE f.event=e.id AND (f.person=? OR f.person_history_id=?)))")
        args.extend([person, person, person, person])
    if reason:
        owner = " AND f.person=?" if person is not None else ""
        clauses.append(
            f"(e.reason=? OR EXISTS (SELECT 1 FROM event_faces f WHERE f.event=e.id AND f.reason=?{owner}))"
        )
        args.extend([reason, reason])
        if person is not None:
            args.append(person)
    # History categories: success = door-open command granted;
    # failed = everything else (stranger, denied, error).
    if category == "success":
        clauses.append("e.decision='GRANTED'")
    elif category == "failed":
        clauses.append("e.decision<>'GRANTED'")
    elif category not in (None, "all"):
        raise HTTPException(422, "Danh mục lịch sử không hợp lệ")
    if q:
        clauses.append(
            "(p.name LIKE ? OR p.code LIKE ? OR e.person_name LIKE ? OR e.person_code LIKE ? OR e.reason LIKE ? OR EXISTS "
            "(SELECT 1 FROM event_faces f LEFT JOIN people fp ON fp.id=f.person "
            "WHERE f.event=e.id AND (fp.name LIKE ? OR fp.code LIKE ? OR f.person_name LIKE ? OR f.person_code LIKE ?)))")
        args.extend([f"%{q}%"] * 9)
    order = {
        "time_desc": "e.id DESC",
        "time_asc": "e.id ASC",
        "name": "COALESCE(e.person_name,p.name) IS NULL, COALESCE(e.person_name,p.name), e.id DESC",
        "result": "e.decision<>'GRANTED', e.id DESC",
    }.get(sort)
    if order is None:
        raise HTTPException(422, "Cách sắp xếp lịch sử không hợp lệ")
    where = " AND ".join(clauses) or "1"
    with request.app.state.store.transaction(False) as db:
        page = {
            r["id"]: dict(r, faces=[])
            for r in db.execute(
                f"""SELECT e.*, COALESCE(e.person_name,p.name) AS name, COALESCE(e.person_code,p.code) AS code FROM events e LEFT JOIN people p ON p.id=e.person
                    WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?""",
                (*args, limit, offset),
            )
        }
        if page:
            slots = ",".join("?" for _ in page)
            for row in db.execute(
                f"""SELECT f.event, f.position, f.person, f.person_history_id, f.reason, COALESCE(f.person_name,p.name) AS name, COALESCE(f.person_code,p.code) AS code FROM event_faces f
                    LEFT JOIN people p ON p.id=f.person WHERE f.event IN ({slots})
                    ORDER BY f.event, f.position""", tuple(page)
            ):
                page[row["event"]]["faces"].append(dict(row))
        return list(page.values())


@router.get("/access/events/summary")
def events_summary(
    request: Request, actor=Depends(current_admin), device: str | None = None,
    person: int | None = None, since: int | None = None, until: int | None = None,
    q: str | None = None,
):
    """Counts for history tabs and door-open totals per person.

    Scope is the current device/person/time filter; category and decision
    filters are intentionally excluded so tab counts stay comparable.
    """
    clauses, args = ["e.reason NOT IN ('no_face','duplicate_frame','sample_collected','duplicate_sample','context_changed')"], []
    for predicate, value in (("e.device=?", device), ("e.time>=?", since), ("e.time<?", until)):
        if value is not None:
            clauses.append(predicate)
            args.append(value)
    if person is not None:
        clauses.append("(e.person=? OR e.person_history_id=? OR EXISTS (SELECT 1 FROM event_faces f WHERE f.event=e.id AND (f.person=? OR f.person_history_id=?)))")
        args.extend([person, person, person, person])
    if q:
        clauses.append(
            "(EXISTS (SELECT 1 FROM people p WHERE p.id=e.person AND (p.name LIKE ? OR p.code LIKE ?)) "
            "OR e.person_name LIKE ? OR e.person_code LIKE ? "
            "OR e.reason LIKE ? OR EXISTS (SELECT 1 FROM event_faces f LEFT JOIN people fp ON fp.id=f.person "
            "WHERE f.event=e.id AND (fp.name LIKE ? OR fp.code LIKE ? OR f.person_name LIKE ? OR f.person_code LIKE ?)))")
        args.extend([f"%{q}%"] * 9)
    where = " AND ".join(clauses) or "1"
    with request.app.state.store.transaction(False) as db:
        row = db.execute(
            f"""SELECT COUNT(*) total,
                       SUM(e.decision='GRANTED') success,
                       SUM(e.decision<>'GRANTED') failed
                FROM events e WHERE {where}""", args).fetchone()
        opens = [dict(r) for r in db.execute(
            f"""SELECT COALESCE(e.person,e.person_history_id) AS person,
                       COALESCE(e.person_name,p.name) AS name,
                       COALESCE(e.person_code,p.code) AS code,
                       MAX(e.person IS NULL AND e.person_history_id IS NOT NULL) AS deleted,
                       COUNT(*) count
                FROM events e LEFT JOIN people p ON p.id=e.person
                WHERE {where} AND e.decision='GRANTED'
                GROUP BY COALESCE(e.person,e.person_history_id) ORDER BY count DESC, name""", args)]
    return {"all": row[0] or 0, "success": row[1] or 0, "failed": row[2] or 0,
            "opens_by_person": opens, "since": since, "until": until}
