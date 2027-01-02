import secrets
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from smartdoor.liveness import Liveness, LivenessResult, minifasnet_tensor, mode_from_env
from smartdoor.protocol import VERIFY, Pending, Ticket
from smartdoor.server import create_app
from smartdoor.setup import provision
from smartdoor.vision import Observation, Probe


def test_crop_keeps_bgr_scale_and_clips_border_box():
    image = np.zeros((480, 640, 3), np.uint8)
    image[:] = (12, 105, 230)
    for box in ((0, 0, 100, 120), (540, 360, 100, 120), (-5, -5, 100, 120), (600, 400, 100, 120)):
        for scale in (2.7, 4.0):
            tensor = minifasnet_tensor(image, box, scale)
            assert tensor.shape == (1, 3, 80, 80) and tensor.dtype == np.float32
            np.testing.assert_array_equal(tensor[0, :, 20, 20], [12, 105, 230])


def test_mode_defaults_to_enforce_and_unknown_fails_closed():
    assert mode_from_env({}) == "enforce"
    assert mode_from_env({"SMARTDOOR_LIVENESS_MODE": "observe"}) == "observe"
    assert mode_from_env({"SMARTDOOR_LIVENESS_MODE": "off"}) == "off"
    assert mode_from_env({"SMARTDOOR_LIVENESS_MODE": "banana"}) == "enforce"


def test_door_launcher_defaults_to_enforce():
    # SmartDoorRun calls door.ps1 without -LivenessMode, so the script
    # default is the production default across restarts.
    from pathlib import Path
    script = (Path(__file__).resolve().parents[1] / "scripts" / "door.ps1").read_text(encoding="utf-8")
    assert '[string]$LivenessMode="enforce"' in script


def test_missing_models_are_unavailable_never_checked(tmp_path):
    checker = Liveness(tmp_path, mode="observe")
    result = checker.evaluate(np.zeros((100, 100, 3), np.uint8), (0, 0, 80, 80))
    assert result.status == "unavailable" and result.score is None
    assert checker.status()["ready"] is False and checker.status()["error"]
    assert Liveness(tmp_path, mode="off").evaluate(None, None).status == "not_checked"


def fake_session(logits):
    return SimpleNamespace(
        run=lambda *_: [np.array([logits], np.float32)],
        get_inputs=lambda: [SimpleNamespace(name="input", shape=[1, 3, 80, 80])],
        get_outputs=lambda: [SimpleNamespace(name="output", shape=[1, 3])],
    )


@pytest.mark.parametrize("second,expected", [([0, 8, 0], "live"), ([8, 0, 0], "uncertain"),
                                             ([0, 1, 0], "uncertain")])
def test_both_networks_must_agree(tmp_path, second, expected):
    checker = Liveness(tmp_path, mode="observe")
    checker._sessions = [(fake_session([0, 8, 0]), "input", "output", 2.7),
                         (fake_session(second), "input", "output", 4.0)]
    result = checker.evaluate(np.zeros((100, 100, 3), np.uint8), (10, 10, 80, 80))
    assert result.status == expected and 0 <= result.score <= 1 and len(result.scores) == 2


def test_agreement_on_spoof(tmp_path):
    checker = Liveness(tmp_path, mode="observe")
    checker._sessions = [(fake_session([9, 0, 0]), "input", "output", 2.7),
                         (fake_session([0, 0, 8]), "input", "output", 4.0)]
    assert checker.evaluate(np.zeros((100, 100, 3), np.uint8), (10, 10, 80, 80)).status == "spoof"


class FixtureVision:
    """Body prefix selects the liveness verdict: live/spoof/uncertain/unavailable."""

    def observe(self, body, *, enrolling=False):
        if body == b"no_face":
            return Observation("no_face")
        vector = np.zeros(128, dtype="<f4")
        vector[0] = 1
        if enrolling:
            vector[2 + sum(body) % 100] = 0.18
            return Observation("face", vector.tobytes(), count=1)
        if body.startswith(b"multiple"):
            probe = Probe("face", vector.tobytes())
            return Observation("multiple_faces", boxes=((0, 0, 100, 100), (120, 0, 100, 100)),
                               probes=(probe, probe), count=2)
        status = body.decode().split("-")[0]
        score = {"live": 0.99, "spoof": 0.01, "uncertain": 0.5}.get(status)
        return Observation("face", vector.tobytes(), count=1,
                           liveness=LivenessResult(status, score=score))


@pytest.fixture
def lab(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="https://testserver") as client:
        provision(app.state.store, "admin", "testing-only-pass")
        assert client.post("/api/v1/login",
                           json={"username": "admin", "password": "testing-only-pass"}).status_code == 200
        app.state.vision = FixtureVision()
        with app.state.store.transaction(False) as db:
            keys = dict(db.execute("SELECT id,secret FROM devices"))
        boot = secrets.token_hex(16)

        def scan(body):
            ticket = Ticket.new("webcam-demo", boot)
            response = client.post(VERIFY, content=body,
                                   headers=ticket.headers(keys["webcam-demo"], VERIFY, body))
            assert response.status_code == 200, response.text
            return Pending(ticket).consume(keys["webcam-demo"], response.text)

        person = client.post("/api/v1/people",
                             json={"code": "A", "name": "An", "consent": True}).json()["id"]
        assert client.post("/api/v1/enrollments",
                           json={"device": "webcam-demo", "person": person}).status_code == 201
        for i in range(5):
            scan(f"sample-{i}".encode())
        assert client.put(f"/api/v1/people/{person}/permission",
                          json={"device": "webcam-demo", "allowed": True}).is_success
        scan(b"no_face")
        yield app, scan


def test_observe_mode_logs_score_but_never_blocks(lab):
    app, scan = lab
    app.state.liveness.mode = "observe"
    assert scan(b"spoof-1")[1].startswith("confirm_face")
    assert scan(b"spoof-2")[0] == "GRANTED"
    with app.state.store.transaction(False) as db:
        rows = db.execute(
            "SELECT liveness_status,liveness_score,liveness_mode FROM events "
            "WHERE liveness_status IS NOT NULL ORDER BY id").fetchall()
    assert rows and all(r[0] == "spoof" and r[2] == "observe" for r in rows)


def test_enforce_blocks_spoof_but_retries_next_frame(lab):
    app, scan = lab
    app.state.liveness.mode = "enforce"
    assert scan(b"spoof-1")[1].startswith("liveness_retry")
    assert scan(b"uncertain-1")[1].startswith("liveness_retry")
    # Spoof/uncertain frames are not identity-confirmation evidence in
    # enforce mode: two permitted live frames are required.
    assert scan(b"live-1")[1].startswith("confirm_face")
    assert scan(b"live-2")[0] == "GRANTED"


def test_enforce_unavailable_fails_open_and_is_recorded(lab):
    app, scan = lab
    app.state.liveness.mode = "enforce"
    assert scan(b"unavailable-1")[1].startswith("confirm_face")
    assert scan(b"unavailable-2")[0] == "GRANTED"
    with app.state.store.transaction(False) as db:
        row = db.execute("SELECT liveness_status FROM events ORDER BY id DESC LIMIT 1").fetchone()
    assert row[0] == "unavailable"


def test_enforce_multiple_faces_without_liveness_does_not_bypass(lab):
    app, scan = lab
    app.state.liveness.mode = "enforce"
    assert scan(b"multiple-1")[1].startswith("liveness_retry")
    assert scan(b"multiple-2")[1].startswith("liveness_retry")
