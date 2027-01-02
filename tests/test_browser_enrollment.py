import io
import json
import secrets
import numpy as np
from fastapi.testclient import TestClient
from PIL import Image
from smartdoor.protocol import VERIFY, Pending, Ticket
from smartdoor.server import create_app
from smartdoor.setup import provision
from smartdoor.storage import now_ms
from smartdoor.vision import Observation, PROFILE, revision

POSES = [
    {"roll": 0, "yaw": 0, "pitch": 0.45},
    {"roll": 0, "yaw": -0.3, "pitch": 0.45},
    {"roll": 0, "yaw": 0.3, "pitch": 0.45},
    {"roll": -15, "yaw": 0, "pitch": 0.45},
    {"roll": 15, "yaw": 0, "pitch": 0.45},
]
BOOT = secrets.token_hex(16)


class Vision:
    def __init__(self):
        self.i = 0
        self.base = 0

    def observe(self, body, enrolling=False, stream=None):
        v = np.zeros(128, dtype="<f4")
        v[self.base] = 1
        v[2 + (self.i % 100)] = 0.35
        pose = POSES[self.i % len(POSES)]
        self.i += 1
        return Observation("face", v.tobytes(), count=1, pose=pose)


def jpeg(i=0):
    b = io.BytesIO()
    im = Image.new("RGB", (320, 240), (120, 120, 120))
    im.putpixel((i % 320, (i // 320) % 240), (255, 0, 0))
    im.save(b, "JPEG")
    return b.getvalue()


def setup(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="https://testserver") as c:
        provision(app.state.store, "admin", "testing-only-pass")
        assert (
            c.post(
                "/api/v1/login",
                json={"username": "admin", "password": "testing-only-pass"},
            ).status_code
            == 200
        )
        app.state.vision = Vision()
        with app.state.store.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO devices(id,simulated,secret,threshold,margin,profile,calibration) VALUES('door-kit',0,'0000000000000000000000000000000000000000000000000000000000000000',0.72,0.06,?,?)",
                (
                    PROFILE,
                    '{"profile":"'
                    + PROFILE
                    + '","threshold":0.72,"margin":0.06,"gallery_revision":0}',
                ),
            )
        yield app, c


def make_person(c, code="A", name="An"):
    return c.post(
        "/api/v1/people", json={"code": code, "name": name, "consent": True}
    ).json()["id"]


def collect(app, c, person):
    """Web-camera collection; returns (pending_id, last response json)."""
    r = c.post(
        "/api/v1/browser-enrollments",
        json={
            "person": person,
            "device": "door-kit",
            "samples": 5,
            "label": "khong-kinh",
            "mode": "guided",
        },
        headers={"Origin": "https://testserver"},
    )
    assert r.status_code == 201, r.text
    s = r.json()
    pending, last = None, None
    for i in range(30):
        with app.state.store.transaction() as db:
            db.execute("UPDATE browser_enrollments SET last_frame_at=0")
        r = c.post(
            f"/api/v1/browser-enrollments/{s['token']}/frame",
            content=jpeg(i),
            headers={
                "Origin": "https://testserver",
                "X-Lease": s["lease"],
                "X-Frame-Seq": str(i + 1),
                "X-Idempotency-Key": secrets.token_hex(8),
                "Content-Type": "image/jpeg",
            },
        )
        assert r.status_code == 200, r.text
        last = r.json()
        pending = last["pending_id"] or pending
        if pending:
            break
    assert pending, last
    return pending, last


def shadow_frames(app, n, vector=None):
    from smartdoor.browser_enrollment import shadow_score

    with app.state.store.transaction() as db:
        device = db.execute("SELECT * FROM devices WHERE id='door-kit'").fetchone()
        gate = None
        for _ in range(n):
            obs = (
                Observation("face", vector.tobytes(), count=1)
                if vector is not None
                else app.state.vision.observe(jpeg())
            )
            gate = shadow_score(db, device, obs)
        return gate


def pending_row(app, pending):
    with app.state.store.transaction(False) as db:
        row = db.execute(
            "SELECT * FROM pending_enrollments WHERE id=?", (pending,)
        ).fetchone()
        return dict(row) if row else None


def door_scan(c, body):
    ticket = Ticket.new("door-kit", BOOT)
    r = c.post(VERIFY, content=body, headers=ticket.headers("00" * 32, VERIFY, body))
    assert r.status_code == 200, r.text
    return Pending(ticket).consume("00" * 32, r.text)[:2]



def cycle(app, person):
    with app.state.store.transaction(False) as db:
        row = db.execute(
            "SELECT * FROM phone_enrollment_cycles WHERE person=?", (person,)
        ).fetchone()
        return dict(row) if row else None


def make_pending(app, person, base=0, conclusion="self_check_failed"):
    vec = np.zeros(128, dtype="<f4")
    vec[base] = 1
    with app.state.store.transaction() as db:
        pending = db.execute(
            "INSERT INTO pending_enrollments(person,device,label,mode,bins,sample_count,state,created_at,expires,gallery_revision,test_stats) "
            "VALUES(?,'door-kit','thuong','guided',?,5,'pending',?,?,?,?)",
            (person, json.dumps(["frontal", "turn_left", "turn_right"]),
             now_ms(), now_ms() + 3_600_000, revision(db),
             json.dumps({"conclusion": conclusion})),
        ).lastrowid
        for i in range(5):
            v = vec.copy()
            v[2 + i] = 0.35
            db.execute(
                "INSERT INTO pending_templates(pending,vector,bin,quality) VALUES(?,?,?,1)",
                (pending, v.tobytes(),
                 ["frontal", "frontal", "frontal", "turn_left", "turn_right"][i]),
            )
    return pending


def test_browser_same_camera_check_activates_and_grants_immediately(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        pending, last = collect(app, c, person)
        # No door trip, no test button, no activate/permission button.
        assert last["auto_state"] == "activated"
        assert last["allowed"] is True
        assert "Không cần ra cửa xác nhận" in last["instruction"]
        row = pending_row(app, pending)
        assert row["state"] == "activated"
        stats = json.loads(row["test_stats"])
        assert stats["check"] == "same_camera"
        assert stats["old_samples"]["exists"] is False  # new person: quality only
        assert stats["permission_granted"] is True and stats["attempt"] == 1
        with app.state.store.transaction(False) as db:
            assert db.execute("SELECT source FROM enrollment_sessions").fetchone()[0] == "browser_camera"
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 5
            assert db.execute("SELECT COUNT(*) FROM pending_templates").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM permissions WHERE person=?", (person,)).fetchone()[0] == 1
        assert cycle(app, person)["attempt_count"] == 1
        assert cycle(app, person)["awaiting_session"] is not None
        rows = c.get(f"/api/v1/browser-enrollments/pending?person={person}").json()
        assert rows[0]["state"] == "activated" and rows[0]["allowed"] is True
        assert rows[0]["phone_cycle"]["attempt_count"] == 1


def test_first_door_visit_opens_and_resets_phone_cycle(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        collect(app, c, person)
        assert door_scan(c, b"door-confirm") == ("DENIED", "confirm_face")
        assert door_scan(c, b"door-open") == ("GRANTED", "authorized")
        state = cycle(app, person)
        assert state["attempt_count"] == 0 and state["awaiting_session"] is None
        assert state["must_use_esp32"] == 0


def test_existing_person_compared_with_old_samples_and_history(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        collect(app, c, person)
        door_scan(c, b"confirm")
        door_scan(c, b"open")
        pending, last = collect(app, c, person)
        assert last["auto_state"] == "activated"
        stats = json.loads(pending_row(app, pending)["test_stats"])
        assert stats["old_samples"]["exists"] is True
        assert stats["old_samples"]["own_median"] >= 0.45
        assert stats["history"]["grants"] >= 1
        assert stats["history"]["grant_score_median"] is not None


def test_self_check_failure_quality_and_old_mismatch_not_applied(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        # Quality: only frontal bin in guided mode.
        pending = make_pending(app, person, conclusion=None)
        with app.state.store.transaction() as db:
            db.execute("UPDATE pending_templates SET bin='frontal' WHERE pending=?", (pending,))
        c.get(f"/api/v1/browser-enrollments/pending?person={person}")
        row = pending_row(app, pending)
        stats = json.loads(row["test_stats"])
        assert row["state"] == "pending" and stats["conclusion"] == "self_check_failed"
        assert any("góc" in r for r in stats["reasons"])
        with app.state.store.transaction(False) as db:
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM permissions").fetchone()[0] == 0
        c.delete(f"/api/v1/browser-enrollments/pending/{pending}",
                 headers={"Origin": "https://testserver"})
        # Old-sample mismatch: own template is a different identity direction.
        collect(app, c, person)
        pending2 = make_pending(app, person, base=10, conclusion=None)
        c.get(f"/api/v1/browser-enrollments/pending?person={person}")
        stats2 = json.loads(pending_row(app, pending2)["test_stats"])
        assert stats2["conclusion"] == "self_check_failed"
        assert stats2["old_samples"]["own_median"] < 0.45


def test_pause_unlock_respected_and_recognition_pause_blocks_collection(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        assert c.post("/api/v1/devices/door-kit/pause",
                      json={"mode": "unlock", "until_reenabled": True}).status_code == 200
        pending, _ = collect(app, c, person)
        assert pending_row(app, pending)["state"] == "activated"
        assert door_scan(c, b"paused-door") == ("DENIED", "paused_unlock")
        # Recognized under pause-unlock confirms the phone cycle.
        assert cycle(app, person)["attempt_count"] == 0
        assert c.delete("/api/v1/devices/door-kit/pause").status_code == 200
        assert c.post("/api/v1/devices/door-kit/pause",
                      json={"mode": "recognition", "until_reenabled": True}).status_code == 200
        other = make_person(c, "B", "Binh")
        r = c.post("/api/v1/browser-enrollments",
                   json={"person": other, "device": "door-kit"},
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 409


class BadDoorVision:
    """Face nearest the enrolled person but below the 0.72 door threshold."""
    def observe(self, body, enrolling=False, stream=None):
        v = np.zeros(128, dtype="<f4")
        v[0] = 0.65
        v[1] = 0.76
        return Observation("face", v.tobytes(), count=1,
                           pose={"roll": 0, "yaw": 0, "pitch": 0.45})


def fail_at_door(app, c, n=10):
    good = app.state.vision
    app.state.vision = BadDoorVision()
    try:
        return [door_scan(c, f"bad-{i}-{secrets.token_hex(4)}".encode()) for i in range(n)]
    finally:
        app.state.vision = good


def test_phone_cycle_failures_recollect_then_mandatory_esp32(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        for attempt in (1, 2, 3):
            collect(app, c, person)
            assert cycle(app, person)["attempt_count"] == attempt
            reasons = fail_at_door(app, c)
            assert all(r == ("DENIED", "unknown") for r in reasons), reasons
            state = cycle(app, person)
            assert state["awaiting_session"] is None
            failure = json.loads(state["last_failure"])
            assert failure["attempt"] == attempt and failure["best"] < 0.72
            assert state["must_use_esp32"] == (1 if attempt == 3 else 0)
            got = c.get("/api/v1/browser-enrollments/phone-cycle",
                        params={"person": person}).json()
            assert got["must_use_esp32"] is (attempt == 3)
        # Fourth phone collection is blocked server-side.
        r = c.post("/api/v1/browser-enrollments",
                   json={"person": person, "device": "door-kit"},
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 409 and "ESP32" in r.text
        # ESP32 enrollment clears the lock for future phone enrollment.
        r = c.post("/api/v1/enrollments",
                   json={"device": "door-kit", "person": person, "samples": 5,
                         "label": "thuong", "mode": "guided"},
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 201, r.text
        reasons = [door_scan(c, f"esp-{i}".encode())[1] for i in range(5)]
        assert reasons[-1] == "enrollment_complete", reasons
        state = cycle(app, person)
        assert state["attempt_count"] == 0 and state["must_use_esp32"] == 0
        r = c.post("/api/v1/browser-enrollments",
                   json={"person": person, "device": "door-kit"},
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 201, r.text


def test_admin_reset_phone_cycle_requires_reason(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        collect(app, c, person)
        fail_at_door(app, c)
        assert cycle(app, person)["attempt_count"] == 1
        r = c.post("/api/v1/browser-enrollments/phone-cycle/reset",
                   json={"person": person, "reason": "x"},
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 422
        r = c.post("/api/v1/browser-enrollments/phone-cycle/reset",
                   json={"person": person, "reason": "ánh sáng cửa đã sửa"},
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 200 and r.json()["attempt_count"] == 0


def test_manual_shadow_diagnostic_still_available(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c, "B", "Binh")
        pending = make_pending(app, person)
        r = c.post(f"/api/v1/browser-enrollments/pending/{pending}/test",
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 200, r.text
        bad = np.zeros(128, dtype="<f4")
        bad[1] = 1
        shadow_frames(app, 5, bad)
        stats = json.loads(pending_row(app, pending)["test_stats"])
        assert stats["skipped"] == 5 and not stats["scores"]
        shadow_frames(app, 20, bad)
        row = pending_row(app, pending)
        stats = json.loads(row["test_stats"])
        assert row["state"] == "pending" and stats["conclusion"] == "failed"
        with app.state.store.transaction(False) as db:
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM permissions").fetchone()[0] == 0


def test_legacy_testing_row_rejoins_same_camera_flow(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        pending = make_pending(app, person, conclusion=None)
        with app.state.store.transaction() as db:
            db.execute(
                "UPDATE pending_enrollments SET state='testing',test_expires=?,test_stats=? WHERE id=?",
                (now_ms() + 60_000, json.dumps({"conclusion": None, "auto": True, "cycle": 1}), pending),
            )
        rows = c.get(f"/api/v1/browser-enrollments/pending?person={person}").json()
        assert rows[0]["state"] == "activated" and rows[0]["allowed"] is True


def test_manual_unlock_block_retries_automatically(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        with app.state.store.transaction() as db:
            db.execute("UPDATE devices SET manual_until=? WHERE id='door-kit'",
                       (now_ms() + 60_000,))
        pending, _ = collect(app, c, person)
        row = pending_row(app, pending)
        stats = json.loads(row["test_stats"])
        assert row["state"] == "approved" and stats["block_reason"] == "manual_unlock"
        with app.state.store.transaction() as db:
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM permissions").fetchone()[0] == 0
            db.execute("UPDATE devices SET manual_until=NULL WHERE id='door-kit'")
        rows = c.get(f"/api/v1/browser-enrollments/pending?person={person}").json()
        assert rows[0]["state"] == "activated" and rows[0]["allowed"] is True


def test_separation_block_rolls_back_activation(tmp_path):
    for app, c in setup(tmp_path):
        other = make_person(c, "B", "Binh")
        vec = np.zeros(128, dtype="<f4")
        vec[0] = 1
        person = make_person(c)
        with app.state.store.transaction() as db:
            sid = db.execute(
                "INSERT INTO enrollment_sessions(person,created_at,label,profile,sample_count,active,source) "
                "VALUES(?,?, 'thuong',?,1,1,'web')",
                (other, now_ms(), PROFILE),
            ).lastrowid
            db.execute(
                "INSERT INTO templates(person,profile,vector,session) VALUES(?,?,?,?)",
                (other, PROFILE, vec.tobytes(), sid),
            )
            pending = db.execute(
                "INSERT INTO pending_enrollments(person,device,label,mode,bins,sample_count,state,created_at,expires,gallery_revision,test_stats) "
                "VALUES(?,'door-kit','thuong','guided','[]',5,'approved',?,?,?,?)",
                (
                    person,
                    now_ms(),
                    now_ms() + 3_600_000,
                    revision(db),
                    json.dumps({"conclusion": "passed", "scores": [0.9]}),
                ),
            ).lastrowid
            for _ in range(5):
                db.execute(
                    "INSERT INTO pending_templates(pending,vector) VALUES(?,?)",
                    (pending, vec.tobytes()),
                )
        c.get(f"/api/v1/browser-enrollments/pending?person={person}")
        row = pending_row(app, pending)
        stats = json.loads(row["test_stats"])
        assert row["state"] == "pending" and stats["conclusion"] == "blocked"
        assert stats["block_reason"] == "separation"
        with app.state.store.transaction(False) as db:
            # No half activation: subject has no session/templates at all.
            assert db.execute(
                "SELECT COUNT(*) FROM templates WHERE person=?", (person,)
            ).fetchone()[0] == 0
            assert db.execute(
                "SELECT COUNT(*) FROM enrollment_sessions WHERE person=?", (person,)
            ).fetchone()[0] == 0
            assert db.execute(
                "SELECT COUNT(*) FROM templates WHERE person=?", (other,)
            ).fetchone()[0] == 1
            # Blocked activation grants nothing either.
            assert db.execute(
                "SELECT COUNT(*) FROM permissions WHERE person=?", (person,)
            ).fetchone()[0] == 0


def test_delete_person_keeps_door_history(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c, "A01", "An Nguyen")
        c.put(
            f"/api/v1/people/{person}/permission",
            json={"device": "door-kit", "allowed": True},
        )
        collect(app, c, person)
        assert door_scan(c, b"door-confirm") == ("DENIED", "confirm_face")
        assert door_scan(c, b"door-open") == ("GRANTED", "authorized")

        assert c.delete(f"/api/v1/people/{person}").status_code == 200
        with app.state.store.transaction(False) as db:
            assert db.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 0
            for table in (
                "templates", "permissions", "enrollment_sessions",
                "pending_enrollments", "browser_enrollments",
                "phone_enrollment_cycles",
            ):
                assert db.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE person=?", (person,)
                ).fetchone()[0] == 0, table
            grant = db.execute(
                "SELECT person,person_name,person_code,person_history_id FROM events "
                "WHERE decision='GRANTED'"
            ).fetchone()
            assert grant[0] is None
            assert tuple(grant[1:]) == ("An Nguyen", "A01", person)
        visits = c.get(
            "/api/v1/access/visits", params={"device": "door-kit", "q": "An Nguyen"}
        ).json()
        assert visits["counts"]["success"] == 1
        assert visits["opens_by_person"][0]["name"] == "An Nguyen"
        assert visits["opens_by_person"][0]["deleted"] is True
        assert visits["rows"][0]["people"][0]["deleted"] is True
        events = c.get("/api/v1/access/events", params={"person": person}).json()
        assert any(e["decision"] == "GRANTED" and e["name"] == "An Nguyen" for e in events)
        summary = c.get(
            "/api/v1/access/events/summary", params={"device": "door-kit"}
        ).json()
        assert summary["opens_by_person"][0]["name"] == "An Nguyen"
        assert summary["opens_by_person"][0]["deleted"] == 1
        # The same code/name can be registered again as a new person.
        again = make_person(c, "A01", "An Nguyen")
        assert again != person


def test_gate_only_withholds_subject(tmp_path):
    from smartdoor.access import Decision, apply_gate

    gate = {"persons": {7: ("shadow_testing", True)}, "activated": False}
    granted = Decision("GRANTED", "authorized", 7, admitted=frozenset([7]))
    assert apply_gate(granted, gate).reason == "shadow_testing"
    other = Decision("GRANTED", "authorized", 8, admitted=frozenset([8]))
    assert apply_gate(other, gate) is other
    manual = Decision("GRANTED", "manual")
    assert apply_gate(manual, gate) is manual
    waiting = Decision("DENIED", "cooldown", 7, waiting=frozenset([7]))
    assert apply_gate(waiting, gate).reason == "shadow_testing"
    unknown = Decision("DENIED", "unknown")
    relabeled = apply_gate(unknown, gate)
    assert (relabeled.reason, relabeled.person) == ("shadow_testing", 7)


def test_browser_origin_and_door_priority(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        assert (
            c.post(
                "/api/v1/browser-enrollments",
                json={"person": person, "device": "door-kit"},
                headers={"Origin": "https://evil.example"},
            ).status_code
            == 403
        )
        s = c.post(
            "/api/v1/browser-enrollments",
            json={"person": person, "device": "door-kit"},
            headers={"Origin": "https://testserver"},
        ).json()
        app.state.door_waiting = 1
        r = c.post(
            f"/api/v1/browser-enrollments/{s['token']}/frame",
            content=jpeg(),
            headers={
                "Origin": "https://testserver",
                "X-Lease": s["lease"],
                "X-Frame-Seq": "1",
                "X-Idempotency-Key": "a",
                "Content-Type": "image/jpeg",
            },
        )
        assert r.status_code == 409 and "ưu tiên camera cửa" in r.text


def test_people_ids_never_reused_after_delete(tmp_path):
    import sqlite3

    from smartdoor.storage import Store

    # Simulate a pre-AUTOINCREMENT database with deleted-person history.
    folder = tmp_path / "legacy"
    folder.mkdir()
    raw = sqlite3.connect(folder / "smartdoor.db")
    raw.execute(
        "CREATE TABLE people (id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, "
        "name TEXT NOT NULL, consent INTEGER NOT NULL)"
    )
    raw.execute("INSERT INTO people VALUES(1,'A','An',1)")
    raw.commit()
    raw.close()
    store = Store(folder)
    with store.transaction() as db:
        sql = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='people'"
        ).fetchone()[0]
        assert "AUTOINCREMENT" in sql.upper()
        db.execute("DELETE FROM people WHERE id=1")
        new_id = db.execute(
            "INSERT INTO people(code,name,consent) VALUES('A','An',1)"
        ).lastrowid
        assert new_id != 1


class StrangerVision:
    """Unknown face far from every enrolled identity (ambiguous visit)."""
    def observe(self, body, enrolling=False, stream=None):
        v = np.zeros(128, dtype="<f4")
        v[40] = 1
        return Observation("face", v.tobytes(), count=1,
                           pose={"roll": 0, "yaw": 0, "pitch": 0.45})


def stranger_at_door(app, c, n=10):
    good = app.state.vision
    app.state.vision = StrangerVision()
    try:
        return [door_scan(c, f"stranger-{i}-{secrets.token_hex(4)}".encode())
                for i in range(n)]
    finally:
        app.state.vision = good


def test_ambiguous_visit_never_auto_counts_admin_decides(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        collect(app, c, person)
        assert cycle(app, person)["awaiting_session"] is not None
        reasons = stranger_at_door(app, c)
        assert all(r == ("DENIED", "unknown") for r in reasons), reasons
        # Not counted: still awaiting, no failure recorded.
        state = cycle(app, person)
        assert state["awaiting_session"] is not None and state["last_failure"] is None
        alerts = c.get("/api/v1/browser-enrollments/ambiguous",
                       params={"person": person}).json()
        assert len(alerts) == 1 and alerts[0]["frames"] == 10
        # Dismiss: still nothing counted, and a later visit can alert again.
        r = c.post(f"/api/v1/browser-enrollments/ambiguous/{alerts[0]['id']}/dismiss",
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 200, r.text
        assert cycle(app, person)["awaiting_session"] is not None
        stranger_at_door(app, c)
        alerts = c.get("/api/v1/browser-enrollments/ambiguous",
                       params={"person": person}).json()
        assert len(alerts) == 1
        # Confirm: exactly one failed cycle, traceable in audit.
        r = c.post(f"/api/v1/browser-enrollments/ambiguous/{alerts[0]['id']}/confirm",
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 200, r.text
        state = cycle(app, person)
        assert state["awaiting_session"] is None
        failure = json.loads(state["last_failure"])
        assert failure["attempt"] == 1 and failure["source"] == "ambiguous_confirmed"
        with app.state.store.transaction(False) as db:
            actions = [r[0] for r in db.execute(
                "SELECT action FROM audit WHERE action LIKE 'ambiguous%' ORDER BY id")]
        assert actions == ["ambiguous_visit_alert", "ambiguous_visit_dismiss",
                           "ambiguous_visit_alert", "ambiguous_visit_confirm"]
        # Deciding twice is rejected.
        r = c.post(f"/api/v1/browser-enrollments/ambiguous/{alerts[0]['id']}/confirm",
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 404


def test_rename_does_not_rewrite_history_snapshot(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c, "A01", "An Nguyen")
        collect(app, c, person)
        assert door_scan(c, b"rename-confirm") == ("DENIED", "confirm_face")
        assert door_scan(c, b"rename-open") == ("GRANTED", "authorized")
        preview = c.get("/api/v1/devices/door-kit/preview")
        summary = json.loads(preview.headers["X-Face-Results"])
        assert summary["score"] >= summary["threshold"] >= 0.72
        assert summary["runner_up"] is not None
        assert summary["margin"] >= 0.06 and summary["frame_at"] > 0
        assert c.put(f"/api/v1/people/{person}", json={
            "code": "A02", "name": "An Renamed", "consent": True}).status_code == 200
        events = c.get("/api/v1/access/events", params={"person": person}).json()
        grant = next(e for e in events if e["decision"] == "GRANTED")
        assert (grant["name"], grant["code"]) == ("An Nguyen", "A01")
        assert grant["faces"][0]["name"] == "An Nguyen"
        visits = c.get("/api/v1/access/visits", params={"device": "door-kit"}).json()
        assert visits["opens_by_person"][0]["name"] == "An Nguyen"


def test_admin_audit_login_logout_and_identity_changes(tmp_path):
    for app, c in setup(tmp_path):
        assert c.post("/api/v1/login", json={
            "username": "admin", "password": "wrong"}).status_code == 401
        person = make_person(c, "A01", "An Nguyen")
        collect(app, c, person)
        assert c.put(f"/api/v1/people/{person}", json={
            "code": "A02", "name": "An Renamed", "consent": True}).status_code == 200
        assert c.post("/api/v1/logout").status_code == 200
        with app.state.store.transaction(False) as db:
            rows = [(r[0], r[1], r[2]) for r in db.execute(
                "SELECT actor,action,subject FROM audit ORDER BY id")]
        actions = [r[1] for r in rows]
        assert "login" in actions and "login_failed" in actions and "logout" in actions
        assert any(a == "create_person" and "A01/An Nguyen" in subject
                   for _, a, subject in rows)
        assert any(a == "update_person" and "A01/An Nguyen->A02/An Renamed" in subject
                   for _, a, subject in rows)
        assert any(a == "start_browser_enrollment" and "source:browser_camera" in subject
                   for _, a, subject in rows)
        assert any(a == "auto_activate_browser_enrollment"
                   and "permission:granted" in subject and "quality:" in subject
                   for _, a, subject in rows)
        assert all("testing-only-pass" not in subject for _, _, subject in rows)
