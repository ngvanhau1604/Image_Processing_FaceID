"""Simulation (not real-person evidence) for glasses / no-glasses states.

Synthetic unit vectors reproduce the geometry measured on 02/01/2027:
within-state similarity ~0.73-0.76, cross-state ~0.63, door threshold 0.72,
margin 0.20. These tests prove the decision pipeline treats both active
states at full weight and never grants a stranger or a person without
permission. They do NOT prove real faces open the door; that measurement
(10 standard visits per state) is still owed with a real person.

Photo/video: liveness stays in observe mode by Hậu's decision, so a spoof
frame is logged, not blocked (see tests/test_liveness.py). Nothing here
claims photo/video resistance.
"""
import numpy as np

from smartdoor.access import recognize
from smartdoor.storage import Store
from smartdoor.vision import PROFILE, Observation, Probe, session_scores

THRESHOLD, MARGIN = 0.72, 0.20


def unit(*parts):
    v = np.zeros(128, dtype=np.float64)
    for index, value in parts:
        v[index] = value
    return (v / np.linalg.norm(v)).astype("<f4").tobytes()


# Person A: glasses cluster around axis 0, no-glasses cluster tilted so the
# cross-state cosine is ~0.63 (measured median), within-state ~1 here; the
# probe tilts a little more so its same-state score is ~0.80, cross ~0.55.
GLASSES = unit((0, 1.0))
NO_GLASSES = unit((0, 0.63), (1, 0.777))
PROBE_GLASSES = unit((0, 0.80), (2, 0.60))
PROBE_NO_GLASSES = unit((0, 0.63 * 0.80), (1, 0.777 * 0.80), (3, 0.60))
# Person B (enrolled, no permission) and a stranger, both far from A.
OTHER = unit((10, 1.0))
STRANGER = unit((20, 1.0))


def setup(tmp_path):
    store = Store(tmp_path)
    with store.transaction() as db:
        db.execute(
            "INSERT INTO devices(id,secret,profile,threshold,margin,calibration,simulated)"
            " VALUES('door','x',?,?,?,'{}',0)", (PROFILE, THRESHOLD, MARGIN))
        a = db.execute(
            "INSERT INTO people(code,name,consent) VALUES('A','An',1)").lastrowid
        b = db.execute(
            "INSERT INTO people(code,name,consent) VALUES('B','Binh',1)").lastrowid
        for person, label, vector, created in (
                (a, "kinh", GLASSES, 1000),
                (a, "khong-kinh", NO_GLASSES, 2000),  # enrolled later
                (b, "thuong", OTHER, 1500)):
            sid = db.execute(
                "INSERT INTO enrollment_sessions(person,created_at,label,profile,"
                "sample_count,active) VALUES(?,?,?,?,1,1)",
                (person, created, label, PROFILE)).lastrowid
            db.execute(
                "INSERT INTO templates(person,profile,vector,session) VALUES(?,?,?,?)",
                (person, PROFILE, vector, sid))
        db.execute("INSERT INTO permissions(person,device) VALUES(?,'door')", (a,))
    device = {"id": "door", "profile": PROFILE, "threshold": THRESHOLD,
              "margin": MARGIN, "calibration": "{}", "simulated": 0}
    return store, device, a, b


def visit(store, device, vector):
    obs = Observation("face", vector, probes=(Probe("face", vector),), count=1)
    with store.transaction(False) as db:
        faces, scores = recognize(db, device, obs, {}, 0)
    return faces[0], scores


def test_both_states_recognized_at_full_weight(tmp_path):
    store, device, a, _ = setup(tmp_path)
    for probe, label in ((PROBE_GLASSES, "kinh"), (PROBE_NO_GLASSES, "khong-kinh")):
        face, scores = visit(store, device, probe)
        assert face.reason == "permitted" and face.person == a
        assert scores["score"] >= THRESHOLD
        assert scores["score"] - scores["runner_up"] >= MARGIN
        # Diagnostics name the winning state and show the other state lower.
        assert scores["winning_label"] == label
        per = {row["label"]: row["score"] for row in scores["session_scores"]}
        assert per[label] >= THRESHOLD > per["khong-kinh" if label == "kinh" else "kinh"]


def test_older_state_not_discounted_below_threshold(tmp_path):
    # Same-state raw score 0.73 for the older (glasses) session: the old
    # 0.98 recency penalty would have shown 0.7154 and refused the owner.
    store, device, a, _ = setup(tmp_path)
    probe = unit((0, 0.73), (2, np.sqrt(1 - 0.73 ** 2)))
    face, scores = visit(store, device, probe)
    assert abs(scores["score"] - 0.73) < 1e-6
    assert face.reason == "permitted" and face.person == a


def test_stranger_and_no_permission_never_granted(tmp_path):
    store, device, a, b = setup(tmp_path)
    face, scores = visit(store, device, STRANGER)
    assert face.reason == "unknown" and face.person is None
    assert scores["score"] < THRESHOLD
    face, scores = visit(store, device, OTHER)
    assert face.reason == "permission_denied" and face.person == b
    assert scores["score"] >= THRESHOLD  # recognized, still not admitted


def test_session_scores_sorted_with_labels(tmp_path):
    store, device, a, _ = setup(tmp_path)
    with store.transaction(False) as db:
        rows = session_scores(db, a, PROBE_GLASSES)
    assert [row["label"] for row in rows] == ["kinh", "khong-kinh"]
    assert rows[0]["score"] > rows[1]["score"]
    assert session_scores(db, None, PROBE_GLASSES) == []


def test_supplementary_cluster_warning(tmp_path):
    # New no-glasses samples vs old glasses samples: identity proven but
    # cross-state match below the door threshold -> warn, keep both sessions.
    from smartdoor.browser_enrollment import _self_check
    store, device, a, _ = setup(tmp_path)
    with store.transaction() as db:
        # Only the glasses session is active so far; the pending samples are
        # the new no-glasses state.
        db.execute("UPDATE enrollment_sessions SET active=0 WHERE label='khong-kinh'")
        pid = db.execute(
            "INSERT INTO pending_enrollments(person,device,label,mode,bins,"
            "sample_count,state,created_at,expires) VALUES(?,'door','khong-kinh',"
            "'guided','[]',6,'pending',3000,9999999999)", (a,)).lastrowid
        bins = ["frontal", "turn_left", "turn_right", "tilt_left", "tilt_right", "up"]
        for i, bin_name in enumerate(bins):
            vector = unit((0, 0.63), (1, 0.777), (5 + i, 0.05))
            db.execute(
                "INSERT INTO pending_templates(pending,vector,bin,quality)"
                " VALUES(?,?,?,0.9)", (pid, vector, bin_name))
        row = db.execute(
            "SELECT * FROM pending_enrollments WHERE id=?", (pid,)).fetchone()
        passed, stats = _self_check(db, row)
    assert stats["old_samples"]["supplementary_cluster"] is True
    assert "Giữ cả hai phiên" in stats["old_samples"]["supplementary_warning"]
