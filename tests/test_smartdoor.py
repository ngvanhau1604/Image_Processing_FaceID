import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from smartdoor.evaluate import calibrate, fit, summarize
from smartdoor.hardware import PIN_NAMES, board_pins, prepare_firmware, make_tls
from smartdoor.protocol import ACK, VERIFY, Pending, Ticket, mac
from smartdoor.server import create_app
from smartdoor.setup import provision
from smartdoor.storage import data_directory, now_ms
from smartdoor.vision import MAX_PROBES, Observation, Probe, PROFILE, Vision


class FixtureVision:
    def observe(self, body, *, enrolling=False):
        if body in (b"no_face", b"multiple_faces", b"ai_unavailable", b"blurry", b"invalid_jpeg"):
            return Observation(body.decode())
        vector = np.zeros(128, dtype="<f4")
        vector[1 if body.startswith(b"stranger") else 0] = 1
        return Observation("face", vector.tobytes())


class Lab:
    def __init__(self, app, client):
        self.app, self.client = app, client
        self.device = "webcam-demo"
        self.boot = secrets.token_hex(16)
        self.store = app.state.store
        self.keys = {}
        with self.store.transaction(False) as db:
            self.keys = dict(db.execute("SELECT id,secret FROM devices"))

    def post(self, path, body, ticket=None, headers=None):
        ticket = ticket or Ticket.new(self.device, self.boot)
        return self.client.post(
            path, content=body, headers=headers or ticket.headers(self.keys[self.device], path, body)
        )

    def scan(self, body):
        ticket = Ticket.new(self.device, self.boot)
        response = self.post(VERIFY, body, ticket)
        assert response.status_code == 200, response.text
        return (*Pending(ticket).consume(self.keys[self.device], response.text), ticket)

    def admin(self, path, method="GET", body=None):
        return self.client.request(method, "/api/v1/" + path, json=body)

    def enroll(self):
        person = self.admin("people", "POST", {"code": "A", "name": "An", "consent": True}).json()["id"]
        assert self.admin("enrollments", "POST", {"device": self.device, "person": person}).status_code == 201
        for i in range(5):
            assert self.scan(f"sample-{i}".encode())[0] == "DENIED"
        return person

    def clear(self):
        self.scan(b"no_face")
        with self.store.transaction() as db:
            db.execute("UPDATE devices SET empty_since=? WHERE id=?", (now_ms() - 1200, self.device))
        self.scan(b"no_face")


@pytest.fixture
def lab(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="https://testserver") as client:
        provision(app.state.store, "admin", "testing-only-pass")
        assert (
            client.post(
                "/api/v1/login", json={"username": "admin", "password": "testing-only-pass"}
            ).status_code
            == 200
        )
        app.state.vision = FixtureVision()
        yield Lab(app, client)


def test_authorized_unknown_revoked_and_receipts(lab):
    person = lab.enroll()
    lab.clear()
    assert lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True}).is_success
    assert lab.scan(b"first")[1] == "confirm_face"
    assert lab.scan(b"first")[1] == "confirm_face"
    decision, reason, ticket = lab.scan(b"sample")
    assert (decision, reason) == ("GRANTED", "authorized")
    assert lab.scan(b"sample")[1] == "wait_until_clear"
    assert lab.post(VERIFY, b"sample", ticket).status_code == 409
    for state, ms in (("started", 0), ("stopped", 2000), ("started", 0)):
        assert lab.post(ACK, f"{ticket.request}\n{state}\n{ms}".encode()).is_success
    lab.boot = secrets.token_hex(16)
    assert lab.scan(b"sample")[1] == "wait_until_clear"
    assert lab.post(ACK, f"{ticket.request}\nstopped\n2000".encode()).status_code == 404
    lab.clear()
    assert lab.scan(b"stranger")[:2] == ("DENIED", "unknown")
    assert lab.admin(
        f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": False}
    ).is_success
    assert lab.scan(b"sample")[:2] == ("DENIED", "permission_denied")
    event = next(e for e in lab.admin("access/events").json() if e["request"] == ticket.request)
    assert event["execution"] == "stopped" and event["pulse_ms"] == 2000


@pytest.mark.parametrize("age_ms,expected", [(3350, ("GRANTED", "authorized")), (4300, ("DENIED", "confirm_face"))])
def test_real_camera_confirmation_cadence(lab, age_ms, expected):
    person = lab.enroll()
    lab.clear()
    assert lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True}).is_success
    assert lab.scan(b"first")[1] == "confirm_face"
    with lab.store.transaction() as db:
        db.execute("UPDATE events SET time=? WHERE device=? AND id=(SELECT MAX(id) FROM events WHERE device=?)",
                   (now_ms() - age_ms, lab.device, lab.device))
    assert lab.scan(b"second")[:2] == expected


def test_renew_enrollment_abort_consent_and_manual(lab):
    person = lab.enroll()
    assert lab.admin("enrollments", "POST", {"device": lab.device, "person": person}).is_success
    lab.scan(b"other")
    assert lab.scan(b"other")[1] == "duplicate_sample"
    assert lab.admin("access/manual-unlock", "POST", {"device": lab.device}).status_code == 409
    assert lab.admin("enrollments/" + lab.device, "DELETE").is_success
    assert lab.admin("people").json()[0]["samples"] == 5
    assert lab.admin("access/manual-unlock", "POST", {"device": lab.device}).is_success
    assert lab.scan(b"no_face")[:2] == ("GRANTED", "manual")
    assert lab.admin("access/events").json()[0]["execution"] == "pending"
    assert lab.scan(b"no_face")[0] == "DENIED"
    assert lab.admin("enrollments", "POST", {"device": lab.device, "person": person}).status_code == 409
    with lab.store.transaction() as db:
        db.execute("UPDATE events SET time=time-6000 WHERE decision='GRANTED'")
    assert lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True}).is_success
    assert lab.admin("enrollments", "POST", {"device": lab.device, "person": person}).is_success
    lab.scan(b"partial")
    assert lab.admin(f"people/{person}", "PUT", {"name": "An", "code": "A", "consent": False}).is_success
    with lab.store.transaction(False) as db:
        for table in ("templates", "drafts", "enrollments", "permissions"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("reason", ["multiple_faces", "blurry", "invalid_jpeg", "ai_unavailable"])
def test_fail_closed_conditions(lab, reason):
    assert lab.scan(reason.encode())[0] in {"DENIED", "ERROR"}


def test_authenticated_and_bounded(lab):
    ticket = Ticket.new(lab.device, lab.boot)
    headers = ticket.headers(lab.keys[lab.device], VERIFY, b"a")
    assert lab.post(VERIFY, b"b", headers=headers).status_code == 401
    assert lab.post(VERIFY, b"x" * 1_000_001).status_code == 413
    expired = Ticket(ticket.device, ticket.boot, ticket.request, ticket.nonce, now_ms() - 7000)
    assert lab.post(VERIFY, b"a", expired).status_code == 401
    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda _: lab.post(VERIFY, b"a", ticket).status_code, range(2)))
    assert sorted(codes) == [200, 409]
    lab.client.cookies.clear()
    assert lab.admin("devices/health").status_code == 401
    assert lab.admin("enrollments", "POST", {"device": lab.device, "person": 1}).status_code == 401


def test_pending_bound_to_challenge_and_consumed(lab):
    ticket = Ticket.new(lab.device, lab.boot)
    response = lab.post(VERIFY, b"no_face", ticket).text
    pending = Pending(ticket)
    assert pending.consume(lab.keys[lab.device], response)[0] == "DENIED"
    with pytest.raises(ValueError):
        pending.consume(lab.keys[lab.device], response)
    with pytest.raises(ValueError):
        Pending(Ticket.new(lab.device, lab.boot)).consume(lab.keys[lab.device], response)
    with pytest.raises(ValueError):
        Pending(ticket).consume(lab.keys[lab.device], response.replace("DENIED", "GRANTED"))
    from smartdoor.protocol import response_text

    expired = response_text(lab.keys[lab.device], ticket, "GRANTED", "authorized", now_ms() - 1)
    with pytest.raises(ValueError):
        Pending(ticket).consume(lab.keys[lab.device], expired)


@pytest.mark.parametrize("duration", ["4999", "5000", "10000"])
def test_ly03_accepts_only_the_fixed_two_second_command(lab, duration):
    ticket = Ticket.new(lab.device, lab.boot)
    fields = ("GRANTED", "manual", str(now_ms() + 1500), duration)
    signature = mac(lab.keys[lab.device], "reply", *ticket.binding(), *fields)
    with pytest.raises(ValueError, match="invalid decision"):
        Pending(ticket).consume(lab.keys[lab.device], "\n".join((*fields, signature)))


def test_hardware_requires_calibration_and_tls(lab, tmp_path):
    lab.device = "door-kit"
    person = lab.enroll()
    lab.clear()
    lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True})
    a = lab.scan(b"sample")
    b = lab.scan(b"stranger")
    assert a[1] == b[1] == "calibration_required"
    manifest = tmp_path / "labels.csv"
    manifest.write_text(
        f"request,expected_code,session\n{a[2].request},A,visit2\n{b[2].request},UNKNOWN,visit2\n"
    )
    report = calibrate(lab.store, lab.device, manifest, True)
    assert lab.scan(b"first")[1] == "confirm_face"
    assert report["samples"] == 2 and lab.scan(b"sample")[0] == "GRANTED"
    ticket = Ticket.new(lab.device, lab.boot)
    result = lab.client.post(
        "http://testserver" + VERIFY,
        content=b"sample",
        headers=ticket.headers(lab.keys[lab.device], VERIFY, b"sample"),
    )
    assert result.status_code == 401


def test_hardware_provision_and_private_data(lab, tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        board_pins({"sensor": "OV3660"}, True)
    mapping = dict(zip(PIN_NAMES, [11, 9, 8, 10, 12, 18, 17, 16, 15, 13, 6, 7, 4, 5, -1, -1]))
    profile = dict(
        sensor="OV3660",
        pinout_source="synthetic compilation fixture",
        camera=mapping,
        relay=dict(gpio=4, active_high=True),
    )
    with pytest.raises(ValueError):
        board_pins(profile, True)
    make_tls(tmp_path, "127.0.0.1")
    folder = prepare_firmware(
        lab.store, profile, "https://127.0.0.1:8443", "fixture", "private-wifi", "127.0.0.1"
    )
    assert "RELAY_PIN = -1" in (folder / "private_config.h").read_text()
    monkeypatch.setenv("SMARTDOOR_HOME", str(Path(__file__).resolve().parent / "private"))
    with pytest.raises(ValueError):
        data_directory()


def test_metrics():
    with pytest.raises(ValueError):
        fit([(1, 1, 0.9, 0)])
    rows = [
        dict(
            request="1",
            scenario="authorized",
            session="A",
            condition="normal",
            expected_code="A",
            recognized_code="A",
            result="GRANTED",
            pulse="yes",
            pulse_ms="2000",
            latency_ms="120",
        ),
        dict(
            request="2",
            scenario="unknown",
            session="A",
            condition="dim",
            expected_code="UNKNOWN",
            recognized_code="",
            result="TIMEOUT",
            pulse="no",
            pulse_ms="",
            latency_ms="",
        ),
    ]
    report = summarize(rows)
    assert report["by_scenario"]["authorized"]["correct_identity_grants"] == 1
    assert report["by_scenario"]["authorized"]["correct_identity_grant_pct"] == 100
    assert report["latency_p95_ms"] == 120 and report["by_scenario"]["unknown"]["TIMEOUT"] == 1


def test_actual_onnx_cpu(tmp_path):
    from smartdoor.vision import SFACE_FILENAME

    model_dir = data_directory() / "models"
    if not (model_dir / SFACE_FILENAME).exists():
        pytest.skip("Install signed-off OpenCV Zoo models with python -m smartdoor.models")
    frame = np.random.default_rng(74).integers(40, 190, (240, 320, 3), dtype=np.uint8)
    jpeg = cv2.imencode(".jpg", frame)[1].tobytes()
    assert Vision(tmp_path).observe(jpeg).reason == "ai_unavailable"
    vision = Vision(model_dir)
    assert vision.observe(jpeg).reason == "no_face"
    # Exercise the real SFace network on a synthetic ROI, separately from detector accuracy.
    row = np.array([60, 20, 160, 180, 100, 85, 165, 85, 132, 115, 108, 150, 158, 150, 0.99], np.float32)
    vision.detector.landmark_rows = lambda _: [row]
    obs = vision.observe(jpeg)
    assert obs.reason == "face" and len(obs.vector) == 128 * 4
    assert vision.observe(b"invalid").reason == "invalid_jpeg"
    assert PROFILE.startswith("yunet-")


class GroupVision:
    """A, B, C, D are orthogonal test vectors. X is a stranger, ? fails quality."""

    def observe(self, body, *, enrolling=False):
        if body == b"no_face":
            return Observation("no_face")
        labels = body.split(b":")[0]
        boxes = tuple((100 * i, 0, 90, 90) for i in range(len(labels)))
        probes = tuple(
            Probe("blurry") if key == ord("?") else Probe("face", np.eye(128, dtype="<f4")[key].tobytes())
            for key in labels
        )
        if len(labels) > 1:
            return Observation("multiple_faces", None, boxes, probes, len(labels))
        return Observation(probes[0].reason, probes[0].vector, boxes, probes, 1)


def register_group(lab):
    lab.app.state.vision = GroupVision()
    ids = []
    for name in "ABCD":
        profile = dict(name=name, code=name, consent=True)
        person = lab.admin("people", "POST", profile).json()["id"]
        ids.append(person)
        enrollment = dict(device=lab.device, person=person)
        assert lab.admin("enrollments", "POST", enrollment).status_code == 201
        assert lab.admin("enrollments", "POST", enrollment).status_code == 409
        assert lab.scan(b"AB")[1] == "multiple_faces"
        assert lab.admin("access/events").json()[0]["faces"] == []
        for i in range(5):
            expected = "sample_collected" if i < 4 else "enrollment_complete"
            assert lab.scan(f"{name}:{i}".encode())[:2] == ("DENIED", expected)
    return ids


def test_four_independent_enrollments_permissions_and_withdrawal(lab):
    ids = register_group(lab)
    a, b, c, d = ids
    grant = dict(device=lab.device, allowed=True)

    def allow(person):
        return lab.admin(f"people/{person}/permission", "PUT", grant).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(allow, ids)) == [200] * 4
    assert lab.admin("logout", "POST").is_success
    assert lab.admin("login", "POST", dict(username="admin", password="testing-only-pass")).is_success
    profiles = lab.admin("people").json()
    assert len(profiles) == 4
    assert all(p["samples"] == 5 and p["devices"] == [lab.device] for p in profiles)
    for code in "ABCD":
        lab.clear()
        assert lab.scan(code.encode())[1] == "confirm_face"
        assert lab.scan((code + ":next").encode())[:2] == ("GRANTED", "authorized")
    lab.clear()
    assert lab.admin(f"people/{a}/permission", "PUT", dict(grant, allowed=False)).is_success
    assert lab.scan(b"A")[1] == "permission_denied"
    assert lab.scan(b"B")[1] == "confirm_face"
    assert lab.scan(b"B:next")[0] == "GRANTED"
    assert lab.admin(f"people/{a}", "PUT", dict(name="A", code="A", consent=False)).is_success
    assert allow(a) == 409
    assert lab.admin("enrollments", "POST", dict(person=a, device=lab.device)).status_code == 409
    remaining = {p["id"]: (p["samples"], p["devices"]) for p in lab.admin("people").json()}
    assert remaining.pop(a) == (0, [])
    assert remaining == {i: (5, [lab.device]) for i in [b, c, d]}


def test_group_policy_preview_and_history(lab):
    a, b, c, _ = register_group(lab)
    for person in [a, b]:
        assert lab.admin(f"people/{person}/permission", "PUT", dict(device=lab.device, allowed=True)).is_success
    lab.clear()
    assert lab.scan(b"A")[1] == "confirm_face"
    assert lab.admin("access/manual-unlock", "POST", dict(device=lab.device)).is_success
    assert lab.scan(b"AB")[:2] == ("DENIED", "multiple_faces")
    assert lab.scan(b"A:again")[1] == "confirm_face"
    for group, expected in [
        (b"BA", [b, a]), (b"AX", [a, None]), (b"XX", [None, None]),
        (b"ABC", [a, b, c]), (b"A?CX", [a, None, c, None]),
    ]:
        assert lab.scan(group)[:2] == ("DENIED", "multiple_faces")
        preview = lab.admin(f"devices/{lab.device}/preview")
        summary = json.loads(preview.headers["X-Face-Results"])
        assert summary["count"] == len(expected) == len(json.loads(preview.headers["X-Face-Boxes"]))
        assert [f["person"] for f in summary["faces"]] == expected
        assert all(set(f) == {"reason", "person"} for f in summary["faces"])
    assert [f["reason"] for f in summary["faces"]] == ["permitted", "blurry", "permission_denied", "unknown"]
    assert lab.scan(b"no_face")[0] == "DENIED"
    assert lab.scan(b"A")[1] == "confirm_face"
    status, _, ticket = lab.scan(b"A:2")
    assert status == "GRANTED"
    assert lab.post(ACK, f"{ticket.request}\nstopped\n2000".encode()).is_success
    with lab.store.transaction() as db:
        db.executemany(
            "INSERT INTO events(device,boot,request,time,decision,reason) VALUES(?,?,?,?,'DENIED','no_face')",
            [(lab.device, lab.boot, str(i), now_ms()) for i in range(110)],
        )
    path = "access/events?device=webcam-demo"
    recent = lab.admin(path).json()
    assert len(recent) == 100 and all(r["reason"] == "no_face" for r in recent)
    older = lab.admin(path + "&before=" + str(recent[-1]["id"])).json()
    grant = lab.admin(path + "&decision=GRANTED").json()
    assert len(grant) == 1 and grant[0] in older and grant[0]["execution"] == "stopped"
    assert lab.admin(path + "&until=" + str(grant[0]["time"]) + "&decision=GRANTED").json() == []
    groups = lab.admin(path + f"&person={c}&reason=multiple_faces").json()
    assert len(groups) == 2 and all(e["execution"] is None and e["person"] is None for e in groups)
    assert [f["person"] for f in groups[0]["faces"]] == [a, None, c, None]
    assert lab.admin(path + f"&person={c}&reason=permitted").json() == []
    assert lab.admin("access/events?device=door-kit").json() == []
    lab.client.cookies.clear()
    assert lab.admin(f"devices/{lab.device}/preview").status_code == 401
    assert lab.admin(path).status_code == 401


def test_vision_bounds_and_enrollment(monkeypatch, tmp_path):
    from types import SimpleNamespace

    vision = Vision(tmp_path)
    row = [4, 8, 80, 80]
    vision.detector = SimpleNamespace(landmark_rows=lambda _: [row] * (MAX_PROBES + 2))
    calls = []
    monkeypatch.setattr(vision, "_probe", lambda *args: calls.append(1) or Probe("small"))
    jpeg = cv2.imencode(".jpg", np.full((100, 100, 3), 127, np.uint8))[1].tobytes()
    assert vision.observe(jpeg, enrolling=True).reason == "multiple_faces"
    assert not calls
    obs = vision.observe(jpeg)
    assert len(calls) == len(obs.boxes) == MAX_PROBES
    assert obs.reason == "multiple_faces" and obs.vector is None and obs.count == MAX_PROBES + 2


def test_offline_gap_cannot_clear_held_or_resume_confirmation(lab):
    person = lab.enroll()
    lab.clear()
    assert lab.admin(f"people/{person}/permission", "PUT", dict(device=lab.device, allowed=True)).is_success
    assert lab.scan(b"first")[1] == "confirm_face"
    lab.boot = secrets.token_hex(16)
    assert lab.scan(b"next")[1] == "confirm_face"
    assert lab.scan(b"last")[0] == "GRANTED"
    lab.scan(b"no_face")
    with lab.store.transaction() as db:
        db.execute("UPDATE devices SET last_seen=?, empty_since=?", (now_ms() - 15000, now_ms() - 16000))
    assert lab.admin("access/manual-unlock", "POST", dict(device=lab.device)).status_code == 409
    assert lab.scan(b"no_face")[0] == "DENIED"
    assert lab.scan(b"again")[1] == "wait_until_clear"
