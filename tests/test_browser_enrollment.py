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
    Image.new("RGB", (320, 240), (80 + 20 * i, 120, 120)).save(b, "JPEG")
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
            "label": "thuong",
            "mode": "guided",
        },
        headers={"Origin": "https://testserver"},
    )
    assert r.status_code == 201, r.text
    s = r.json()
    pending, last = None, None
    for i in range(5):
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
    assert pending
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


def test_browser_auto_shadow_activate_without_permission(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        with app.state.store.transaction(False) as db:
            before = revision(db)
        pending, last = collect(app, c, person)
        # No pause-unlock, no test button, no activate button: already testing.
        assert last["auto_state"] == "testing"
        assert last["allowed"] is False
        assert "chưa có quyền" in last["instruction"]
        row = pending_row(app, pending)
        assert row["state"] == "testing"
        with app.state.store.transaction(False) as db:
            assert revision(db) == before
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 0
        gate = shadow_frames(app, 15)  # 5 warmup + 10 scored, passing
        assert gate["activated"] is True
        row = pending_row(app, pending)
        assert row["state"] == "activated"
        with app.state.store.transaction(False) as db:
            assert (
                db.execute("SELECT source FROM enrollment_sessions").fetchone()[0]
                == "browser_camera"
            )
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 5
            assert db.execute("SELECT COUNT(*) FROM pending_templates").fetchone()[0] == 0
            # Activation must not grant permission by itself.
            assert db.execute("SELECT COUNT(*) FROM permissions").fetchone()[0] == 0
        rows = c.get(f"/api/v1/browser-enrollments/pending?person={person}").json()
        assert rows[0]["state"] == "activated" and rows[0]["allowed"] is False


def test_authorized_person_opens_immediately_after_auto_activation(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        assert c.put(
            f"/api/v1/people/{person}/permission",
            json={"device": "door-kit", "allowed": True},
        ).status_code == 200
        pending, last = collect(app, c, person)
        assert last["allowed"] is True and "mở cửa ngay" in last["instruction"]
        reasons = [door_scan(c, f"door-{i}".encode())[1] for i in range(15)]
        assert reasons[:14] == ["shadow_testing"] * 14
        assert reasons[14] == "auto_activated"
        assert pending_row(app, pending)["state"] == "activated"
        # Still standing at the door: normal confirm chain opens immediately.
        assert door_scan(c, b"door-confirm") == ("DENIED", "confirm_face")
        assert door_scan(c, b"door-open") == ("GRANTED", "authorized")


def test_unauthorized_activated_waits_for_separate_permission(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        collect(app, c, person)
        reasons = [door_scan(c, f"door-{i}".encode())[1] for i in range(15)]
        assert reasons[14] == "auto_activated"
        assert door_scan(c, b"door-hold") == ("DENIED", "auto_activated_hold")
        assert door_scan(c, b"door-hold-2") == ("DENIED", "auto_activated_hold")
        # Permission is a separate explicit action; then the door opens.
        assert c.put(
            f"/api/v1/people/{person}/permission",
            json={"device": "door-kit", "allowed": True},
        ).status_code == 200
        assert door_scan(c, b"door-confirm") == ("DENIED", "confirm_face")
        assert door_scan(c, b"door-open") == ("GRANTED", "authorized")


def test_pause_unlock_respected_and_recognition_pause_resumes(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        c.put(
            f"/api/v1/people/{person}/permission",
            json={"device": "door-kit", "allowed": True},
        )
        assert c.post(
            "/api/v1/devices/door-kit/pause",
            json={"mode": "unlock", "until_reenabled": True},
        ).status_code == 200
        pending, _ = collect(app, c, person)
        shadow_frames(app, 15)
        assert pending_row(app, pending)["state"] == "activated"
        # Pause-unlock was respected, not cleared by activation.
        assert door_scan(c, b"paused-door") == ("DENIED", "paused_unlock")
        assert c.delete("/api/v1/devices/door-kit/pause").status_code == 200

        other = make_person(c, "B", "Binh")
        app.state.vision.base = 10  # a different synthetic identity
        pending2, _ = collect(app, c, other)
        assert pending_row(app, pending2)["state"] == "testing"
        assert c.post(
            "/api/v1/devices/door-kit/pause",
            json={"mode": "recognition", "until_reenabled": True},
        ).status_code == 200
        row = pending_row(app, pending2)
        assert row["state"] == "pending"
        assert json.loads(row["test_stats"])["conclusion"] == "recognition_paused"
        assert c.delete("/api/v1/devices/door-kit/pause").status_code == 200
        # Clearing the pause resumes the automatic test by itself.
        assert pending_row(app, pending2)["state"] == "testing"


def test_shadow_failure_keeps_pending_and_never_rearms(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c, "B", "Binh")
        pending, _ = collect(app, c, person)
        bad = np.zeros(128, dtype="<f4")
        bad[1] = 1
        shadow_frames(app, 5, bad)  # warmup discarded
        row = pending_row(app, pending)
        stats = json.loads(row["test_stats"])
        assert row["state"] == "testing" and stats["skipped"] == 5
        assert not stats["scores"]
        shadow_frames(app, 20, bad)
        row = pending_row(app, pending)
        stats = json.loads(row["test_stats"])
        assert row["state"] == "pending" and stats["conclusion"] == "failed"
        assert len(stats["scores"]) == 20
        with app.state.store.transaction(False) as db:
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 0
        # Neither the list poll nor standing at the door retests a failure.
        c.get(f"/api/v1/browser-enrollments/pending?person={person}")
        shadow_frames(app, 3)
        assert pending_row(app, pending)["state"] == "pending"


def test_timeout_rearms_and_presence_rearms_after_cycles(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        pending, _ = collect(app, c, person)
        with app.state.store.transaction() as db:
            db.execute(
                "UPDATE pending_enrollments SET test_expires=? WHERE id=?",
                (now_ms() - 1, pending),
            )
        rows = c.get(f"/api/v1/browser-enrollments/pending?person={person}").json()
        assert rows[0]["state"] == "testing"
        assert rows[0]["test_stats"]["cycle"] == 2
        # Exhaust the back-to-back windows: subject presence rearms instead.
        with app.state.store.transaction() as db:
            row = db.execute(
                "SELECT test_stats FROM pending_enrollments WHERE id=?", (pending,)
            ).fetchone()
            stats = json.loads(row[0])
            stats.update(conclusion="timeout", cycle=3)
            db.execute(
                "UPDATE pending_enrollments SET state='pending',test_expires=NULL,test_stats=? WHERE id=?",
                (json.dumps(stats), pending),
            )
        shadow_frames(app, 1)
        row = pending_row(app, pending)
        assert row["state"] == "testing"
        assert json.loads(row["test_stats"])["cycle"] == 4


def test_confident_other_person_does_not_consume_shadow_frames(tmp_path):
    for app, c in setup(tmp_path):
        other = make_person(c, "B", "Binh")
        vec = np.zeros(128, dtype="<f4")
        vec[1] = 1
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
        person = make_person(c)
        pending, _ = collect(app, c, person)
        shadow_frames(app, 3, vec)
        stats = json.loads(pending_row(app, pending)["test_stats"])
        assert stats["other_skipped"] == 3
        assert stats["skipped"] == 0 and not stats["scores"]
        shadow_frames(app, 15)
        assert pending_row(app, pending)["state"] == "activated"


def test_manual_unlock_block_retries_automatically(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        pending, _ = collect(app, c, person)
        with app.state.store.transaction() as db:
            db.execute(
                "UPDATE devices SET manual_until=? WHERE id='door-kit'",
                (now_ms() + 60_000,),
            )
        shadow_frames(app, 15)
        row = pending_row(app, pending)
        stats = json.loads(row["test_stats"])
        assert row["state"] == "approved"
        assert stats["block_reason"] == "manual_unlock"
        with app.state.store.transaction() as db:
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 0
            db.execute("UPDATE devices SET manual_until=NULL WHERE id='door-kit'")
        rows = c.get(f"/api/v1/browser-enrollments/pending?person={person}").json()
        assert rows[0]["state"] == "activated"
        with app.state.store.transaction(False) as db:
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 5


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


def test_delete_person_keeps_door_history(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c, "A01", "An Nguyen")
        c.put(
            f"/api/v1/people/{person}/permission",
            json={"device": "door-kit", "allowed": True},
        )
        collect(app, c, person)
        for i in range(15):
            door_scan(c, f"door-{i}".encode())
        assert door_scan(c, b"door-confirm") == ("DENIED", "confirm_face")
        assert door_scan(c, b"door-open") == ("GRANTED", "authorized")

        assert c.delete(f"/api/v1/people/{person}").status_code == 200
        with app.state.store.transaction(False) as db:
            assert db.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 0
            for table in (
                "templates", "permissions", "enrollment_sessions",
                "pending_enrollments", "browser_enrollments",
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
