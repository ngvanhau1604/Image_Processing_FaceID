import json

from test_browser_enrollment import collect, door_scan, fail_at_door, make_person, setup
from smartdoor.enrollment import _archive_excess
from smartdoor.storage import now_ms
from smartdoor.vision import PROFILE


def test_weak_session_marked_and_diagnostics_preserved(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        collect(app, c, person)
        with app.state.store.transaction(False) as db:
            session = db.execute(
                "SELECT * FROM enrollment_sessions WHERE person=?", (person,)
            ).fetchone()
            templates = db.execute(
                "SELECT bin,quality,diagnostics FROM templates WHERE session=?",
                (session["id"],),
            ).fetchall()
            assert session["health"] == "unknown"
            assert json.loads(session["diagnostics"])["self_check"]["bin_counts"]
            assert {row["bin"] for row in templates} >= {
                "frontal", "turn_left", "turn_right"
            }
        fail_at_door(app, c)
        with app.state.store.transaction(False) as db:
            session = db.execute(
                "SELECT health,health_reason FROM enrollment_sessions WHERE person=?",
                (person,),
            ).fetchone()
            assert session["health"] == "weak"
            assert json.loads(session["health_reason"])["best"] < 0.72
            event = db.execute(
                "SELECT diagnostics FROM events ORDER BY id DESC LIMIT 1"
            ).fetchone()
            # Fake vision has no diagnostics; the column exists and stays null
            # rather than inventing measurements.
            assert event["diagnostics"] is None
        rows = c.get(f"/api/v1/people/{person}/enrollment-sessions").json()
        assert rows[0]["health"] == "weak"
        assert rows[0]["consistency"]["median"] is not None
        assert rows[0]["bin_counts"]["frontal"] == 3


def test_door_confirmed_session_marked(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        collect(app, c, person)
        assert door_scan(c, b"confirm-diag") == ("DENIED", "confirm_face")
        assert door_scan(c, b"open-diag") == ("GRANTED", "authorized")
        with app.state.store.transaction(False) as db:
            row = db.execute(
                "SELECT health,health_reason FROM enrollment_sessions WHERE person=?",
                (person,),
            ).fetchone()
            assert row["health"] == "door_confirmed"
            assert json.loads(row["health_reason"])["score"] >= 0.72


def test_archive_excess_prefers_weak_session(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        ids = []
        with app.state.store.transaction() as db:
            for index, (label, health) in enumerate(
                [
                    ("kinh", "door_confirmed"),
                    ("khong-kinh", "weak"),
                    ("kinh", "unknown"),
                    ("khong-kinh", "unknown"),
                ]
            ):
                ids.append(
                    db.execute(
                        "INSERT INTO enrollment_sessions(person,created_at,label,profile,"
                        "sample_count,active,source,health) VALUES(?,?,?,?,1,1,'browser_camera',?)",
                        (person, now_ms() + index, label, PROFILE, health),
                    ).lastrowid
                )
            archived = _archive_excess(db, person)
            active = {
                row[0]
                for row in db.execute(
                    "SELECT id FROM enrollment_sessions WHERE person=? AND active=1",
                    (person,),
                )
            }
        assert archived == [ids[1]]
        assert ids[0] in active and ids[1] not in active


def test_browser_label_must_be_glasses_state(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        r = c.post(
            "/api/v1/browser-enrollments",
            json={"person": person, "device": "door-kit", "label": "thuong"},
            headers={"Origin": "https://testserver"},
        )
        assert r.status_code == 422
        assert "Có kính hoặc Không kính" in r.text


def test_frontal_majority_selection_and_shadow_warning(tmp_path):
    for app, c in setup(tmp_path):
        person = make_person(c)
        pending, last = collect(app, c, person)
        assert last["final_target"] == 5
        assert last["target"] == 10  # surplus candidates
        with app.state.store.transaction(False) as db:
            row = db.execute(
                "SELECT test_stats FROM pending_enrollments WHERE id=?", (pending,)
            ).fetchone()
            stats = json.loads(row["test_stats"])
            assert stats["selection"]["candidates"] == 10
            assert stats["selection"]["selected"] == 5
            assert stats["selection"]["bin_counts"] == {
                "frontal": 3, "turn_left": 1, "turn_right": 1
            }
            assert stats["quality"]["frontal_ratio"] == 0.6
            assert stats["shadow_self_check"]["mode"] == "shadow"
            # Shadow criteria never block activation in Đợt 4D.
            assert stats["conclusion"] == "passed"


def test_domain_normalization_shadow_never_activates_alt_vectors(tmp_path):
    import io

    import numpy as np
    from PIL import Image

    from smartdoor.browser_enrollment import normalized_domain_jpeg
    from test_browser_enrollment import make_pending

    body = io.BytesIO()
    Image.new("RGB", (960, 720), (180, 120, 80)).save(body, "JPEG", quality=92)
    normalized, diag = normalized_domain_jpeg(body.getvalue())
    assert normalized and diag["width"] == 640 and diag["height"] == 480
    assert diag["jpeg_quality"] == 75

    for app, c in setup(tmp_path):
        person = make_person(c)
        collect(app, c, person)  # old active samples, base direction 0
        pending = make_pending(app, person, base=10, conclusion=None)
        # Original pending vectors point away from old samples; alternate
        # normalized vectors point back to the old identity. Shadow stats
        # must report this without using alt vectors to activate/open.
        with app.state.store.transaction() as db:
            for index, row in enumerate(
                db.execute(
                    "SELECT id FROM pending_templates WHERE pending=? ORDER BY id",
                    (pending,),
                ).fetchall()
            ):
                alt = np.zeros(128, dtype="<f4")
                alt[0] = 1
                alt[20 + index] = 0.2
                db.execute(
                    "UPDATE pending_templates SET alt_vector=? WHERE id=?",
                    (alt.tobytes(), row["id"]),
                )
        c.get(f"/api/v1/browser-enrollments/pending?person={person}")
        with app.state.store.transaction(False) as db:
            row = db.execute(
                "SELECT state,test_stats FROM pending_enrollments WHERE id=?",
                (pending,),
            ).fetchone()
            stats = json.loads(row["test_stats"])
            assert stats["domain_shadow"]["applied"] is False
            assert stats["domain_shadow"]["samples"] == 5
            assert stats["domain_shadow"]["own_median"] > stats["old_samples"]["own_median"]
            # Original samples still fail identity comparison; alt vectors
            # cannot rescue activation or enter templates.
            assert row["state"] == "pending"
            assert stats["conclusion"] == "self_check_failed"
            assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 5
