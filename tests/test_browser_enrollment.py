import io
import secrets
import numpy as np
from fastapi.testclient import TestClient
from PIL import Image
from smartdoor.server import create_app
from smartdoor.setup import provision
from smartdoor.vision import Observation, PROFILE, revision

POSES = [
    {"roll": 0, "yaw": 0, "pitch": 0.45},
    {"roll": 0, "yaw": -0.3, "pitch": 0.45},
    {"roll": 0, "yaw": 0.3, "pitch": 0.45},
    {"roll": -15, "yaw": 0, "pitch": 0.45},
    {"roll": 15, "yaw": 0, "pitch": 0.45},
]


class Vision:
    def __init__(self):
        self.i = 0

    def observe(self, body, enrolling=False, stream=None):
        v = np.zeros(128, dtype="<f4")
        v[0] = 1
        v[2 + self.i] = 0.35
        pose = POSES[self.i % len(POSES)]
        self.i += 1
        return Observation("face", v.tobytes(), count=1, pose=pose)


def jpeg(i=0):
    b = io.BytesIO()
    Image.new("RGB", (320, 240), (80 + 20*i, 120, 120)).save(b, "JPEG")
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
                "INSERT OR REPLACE INTO devices(id,simulated,secret,threshold,margin,profile,calibration) VALUES('door-kit',0,'x',0.72,0.06,?,?)",
                (
                    PROFILE,
                    '{"profile":"'
                    + PROFILE
                    + '","threshold":0.72,"margin":0.06,"gallery_revision":0}',
                ),
            )
        yield app, c


def test_browser_pending_shadow_activate(tmp_path):
    for app, c in setup(tmp_path):
        person = c.post(
            "/api/v1/people", json={"code": "A", "name": "An", "consent": True}
        ).json()["id"]
        with app.state.store.transaction(False) as db:
            before = revision(db)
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
        pending = None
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
            pending = r.json()["pending_id"] or pending
        assert pending
        with app.state.store.transaction(False) as db:
            assert revision(db) == before
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 0
            assert (
                db.execute(
                    "SELECT state FROM pending_enrollments WHERE id=?", (pending,)
                ).fetchone()[0]
                == "pending"
            )
        # activation blocked before shadow approval / pause unlock
        assert (
            c.post(
                f"/api/v1/browser-enrollments/pending/{pending}/activate",
                headers={"Origin": "https://testserver"},
            ).status_code
            == 409
        )
        assert (
            c.post(
                "/api/v1/devices/door-kit/pause",
                json={"mode": "unlock", "until_reenabled": True},
            ).status_code
            == 200
        )
        assert (
            c.post(
                f"/api/v1/browser-enrollments/pending/{pending}/test",
                headers={"Origin": "https://testserver"},
            ).status_code
            == 200
        )
        from smartdoor.browser_enrollment import shadow_score

        with app.state.store.transaction() as db:
            device = db.execute("SELECT * FROM devices WHERE id='door-kit'").fetchone()
            for _ in range(15):  # 5 warmup entry frames discarded + 10 scored
                shadow_score(db, device, app.state.vision.observe(jpeg()))
            assert (
                db.execute(
                    "SELECT state FROM pending_enrollments WHERE id=?", (pending,)
                ).fetchone()[0]
                == "approved"
            )
        r = c.post(
            f"/api/v1/browser-enrollments/pending/{pending}/activate",
            headers={"Origin": "https://testserver"},
        )
        assert r.status_code == 200, r.text
        with app.state.store.transaction(False) as db:
            assert (
                db.execute("SELECT source FROM enrollment_sessions").fetchone()[0]
                == "browser_camera"
            )
            assert (
                db.execute("SELECT COUNT(*) FROM pending_enrollments").fetchone()[0]
                == 0
            )
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 5


def test_browser_origin_and_door_priority(tmp_path):
    for app, c in setup(tmp_path):
        person = c.post(
            "/api/v1/people", json={"code": "A", "name": "An", "consent": True}
        ).json()["id"]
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


def test_shadow_skips_entry_frames_and_concludes_failed(tmp_path):
    for app, c in setup(tmp_path):
        person = c.post(
            "/api/v1/people", json={"code": "B", "name": "Binh", "consent": True}
        ).json()["id"]
        s = c.post(
            "/api/v1/browser-enrollments",
            json={"person": person, "device": "door-kit", "samples": 5},
            headers={"Origin": "https://testserver"},
        ).json()
        pending = None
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
            pending = r.json()["pending_id"] or pending
        c.post(
            "/api/v1/devices/door-kit/pause",
            json={"mode": "unlock", "until_reenabled": True},
        )
        c.post(
            f"/api/v1/browser-enrollments/pending/{pending}/test",
            headers={"Origin": "https://testserver"},
        )
        from smartdoor.browser_enrollment import shadow_score
        import json as _json

        bad = np.zeros(128, dtype="<f4")
        bad[1] = 1
        with app.state.store.transaction() as db:
            device = db.execute("SELECT * FROM devices WHERE id='door-kit'").fetchone()
            for _ in range(5):  # warmup entry frames: discarded, not scored
                shadow_score(db, device, Observation("face", bad.tobytes(), count=1))
            row = db.execute(
                "SELECT state,test_stats FROM pending_enrollments WHERE id=?", (pending,)
            ).fetchone()
            stats = _json.loads(row[1])
            assert row[0] == "testing" and stats["skipped"] == 5 and not stats["scores"]
            for _ in range(20):
                shadow_score(db, device, Observation("face", bad.tobytes(), count=1))
            row = db.execute(
                "SELECT state,test_stats FROM pending_enrollments WHERE id=?", (pending,)
            ).fetchone()
            stats = _json.loads(row[1])
            assert row[0] == "pending" and stats["conclusion"] == "failed"
            assert len(stats["scores"]) == 20
