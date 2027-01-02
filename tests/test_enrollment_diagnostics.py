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
        assert rows[0]["bin_counts"]["frontal"] == 1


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
