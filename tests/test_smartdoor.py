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
        if enrolling:
            # Distinct poses of the same synthetic identity. Keep exact repeats identical.
            vector[2 + sum(body) % 100] = 0.18
        return Observation("face", vector.tobytes(), count=1)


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

    def stop(self, ticket, ago=6100):
        """Simulate a completed pulse and the passage of off time."""
        assert self.post(ACK, f"{ticket.request}\nstopped\n4000".encode()).is_success
        with self.store.transaction() as db:
            db.execute("UPDATE events SET time=?,stopped_at=? WHERE request=?",
                       (now_ms() - 4000 - ago, now_ms() - ago, ticket.request))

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
    assert lab.scan(b"first")[1] == "duplicate_frame"
    assert lab.scan(b"fresh")[1] == "confirm_face"
    decision, reason, ticket = lab.scan(b"sample")
    assert (decision, reason) == ("GRANTED", "authorized")
    assert lab.scan(b"sample")[1] == "duplicate_frame"
    assert lab.post(VERIFY, b"sample", ticket).status_code == 409
    for state, ms in (("started", 0), ("stopped", 4000), ("started", 0)):
        assert lab.post(ACK, f"{ticket.request}\n{state}\n{ms}".encode()).is_success
    lab.boot = secrets.token_hex(16)
    assert lab.scan(b"sample")[1] == "duplicate_frame"
    assert lab.post(ACK, f"{ticket.request}\nstopped\n4000".encode()).status_code == 404
    lab.clear()
    assert lab.scan(b"stranger")[:2] == ("DENIED", "unknown")
    assert lab.admin(
        f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": False}
    ).is_success
    assert lab.scan(b"sample")[:2] == ("DENIED", "permission_denied")
    event = next(e for e in lab.admin("access/events").json() if e["request"] == ticket.request)
    assert event["execution"] == "stopped" and event["pulse_ms"] == 4000


@pytest.mark.parametrize("age_ms,expected", [(3350, ("GRANTED", "authorized")), (4300, ("DENIED", "confirm_face"))])
def test_real_camera_confirmation_cadence(lab, age_ms, expected):
    person = lab.enroll()
    lab.clear()
    assert lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True}).is_success
    assert lab.scan(b"first")[1] == "confirm_face"
    with lab.store.transaction() as db:
        db.execute("UPDATE events SET time=? WHERE device=? AND id=(SELECT MAX(id) FROM events WHERE device=?)",
                   (now_ms() - age_ms, lab.device, lab.device))
    lab.app.state.started_at -= age_ms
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


def test_reenrollment_keeps_current_calibration(lab):
    from smartdoor.vision import calibration_state, revision

    lab.device = "door-kit"
    person = lab.enroll()
    lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True})
    with lab.store.transaction() as db:
        set_test_profile(db, lab.device)
    assert lab.admin("enrollments", "POST", {"device": lab.device, "person": person}).is_success
    for i in range(5):
        lab.scan(f"renew-{i}".encode())
    with lab.store.transaction(False) as db:
        device = db.execute("SELECT * FROM devices WHERE id=?", (lab.device,)).fetchone()
        assert calibration_state(device, revision(db)) == "current"
        metadata = json.loads(device["calibration"])
        assert metadata["transferred_from_revision"] < metadata["gallery_revision"]
    lab.clear()
    assert lab.scan(b"sample")[1] != "calibration_required"



def _full_calibration(db, device, threshold=0.72, margin=0.2):
    from smartdoor.vision import revision
    meta={"gallery_revision": revision(db), "profile": PROFILE,
          "threshold": threshold, "margin": margin}
    db.execute("UPDATE devices SET profile=?,threshold=?,margin=?,calibration=? WHERE id=?",
               (PROFILE, threshold, margin, json.dumps(meta), device))


def test_new_person_enrollment_keeps_current_calibration(lab):
    from smartdoor.vision import calibration_state, revision
    lab.device = "door-kit"
    first = lab.enroll()
    lab.admin(f"people/{first}/permission", "PUT", {"device": lab.device, "allowed": True})
    with lab.store.transaction() as db:
        _full_calibration(db, lab.device)
    second = lab.admin("people", "POST", {"code": "B", "name": "Binh", "consent": True}).json()["id"]
    assert lab.admin("enrollments", "POST", {"device": lab.device, "person": second}).status_code == 201
    for i in range(5):
        lab.scan(f"stranger-{i}".encode())
    with lab.store.transaction(False) as db:
        device = db.execute("SELECT * FROM devices WHERE id=?", (lab.device,)).fetchone()
        assert calibration_state(device, revision(db)) == "current"
        assert json.loads(device["calibration"])["transfer_mode"] == "new_person"
        assert device["threshold"] == 0.72 and device["margin"] == 0.2
    lab.clear()
    assert lab.scan(b"sample")[1] != "calibration_required"


def test_reuse_previous_calibration_web_recovery(lab):
    from smartdoor.vision import calibration_state, revision
    lab.device = "door-kit"
    lab.enroll()
    with lab.store.transaction() as db:
        _full_calibration(db, lab.device)
        # Simulate the pre-fix state: a new person was enrolled and the
        # gallery revision moved past the calibration.
        second = db.execute("INSERT INTO people(code,name,consent) VALUES('B','Binh',1)").lastrowid
        vector = np.zeros(128, dtype="<f4")
        vector[1] = 1
        for _ in range(5):
            db.execute("INSERT INTO templates(person,profile,vector) VALUES(?,?,?)",
                       (second, PROFILE, vector.tobytes()))
    with lab.store.transaction(False) as db:
        device = db.execute("SELECT * FROM devices WHERE id=?", (lab.device,)).fetchone()
        assert calibration_state(device, revision(db)) == "stale"
    response = lab.admin(f"devices/{lab.device}/calibration/reuse-previous", "POST")
    assert response.is_success, response.text
    assert response.json() == {"ok": True, "threshold": 0.72, "margin": 0.2}
    with lab.store.transaction(False) as db:
        device = db.execute("SELECT * FROM devices WHERE id=?", (lab.device,)).fetchone()
        assert calibration_state(device, revision(db)) == "current"
        assert json.loads(device["calibration"])["transfer_mode"] == "reuse_previous_web"
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='recover_calibration_web'").fetchone()[0] == 1
    # Second call is a no-op conflict, not a silent re-apply.
    assert lab.admin(f"devices/{lab.device}/calibration/reuse-previous", "POST").status_code == 409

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


@pytest.mark.parametrize("duration", ["2000", "3999", "4001", "4999", "5000", "10000"])
def test_ly03_accepts_only_the_fixed_four_second_command(lab, duration):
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
        f"request,expected_code,session\n{a[2].request},A,visit2\n{b[2].request},UNKNOWN,visit2\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="hai phiên"):
        calibrate(lab.store, lab.device, manifest, True)
    c, d = lab.scan(b"known-next"), lab.scan(b"stranger-next")
    with manifest.open("a") as output:
        output.write(f"{c[2].request},A,visit3\n{d[2].request},UNKNOWN,visit4\n")
    report = calibrate(lab.store, lab.device, manifest, True)
    assert lab.scan(b"first")[1] == "confirm_face"
    assert report["samples"] == 4 and lab.scan(b"sample")[0] == "GRANTED"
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
    assert "RELAY_PIN = -1" in (folder / "private_config.h").read_text(encoding="utf-8")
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
        if body in (b"no_face", b"ai_unavailable"):
            return Observation(body.decode())
        labels = body.split(b":")[0]
        boxes = tuple((100 * i, 0, 90, 90) for i in range(len(labels)))
        def embedding(key):
            vector = np.eye(128, dtype="<f4")[key]
            if enrolling:
                vector[sum(body) % 32] = 0.18
            return vector.tobytes()

        probes = tuple(
            Probe("blurry") if key == ord("?") else Probe("face", embedding(key))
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
        status, reason, ticket = lab.scan((code + ":next").encode())
        assert (status, reason) == ("GRANTED", "authorized")
        lab.stop(ticket)
    lab.clear()
    assert lab.admin(f"people/{a}/permission", "PUT", dict(grant, allowed=False)).is_success
    assert lab.scan(b"A")[1] == "permission_denied"
    assert lab.scan(b"B:return")[1] == "confirm_face"
    assert lab.scan(b"B:another")[0] == "GRANTED"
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
    status, reason, ticket = lab.scan(b"AB")
    assert (status, reason) == ("GRANTED", "authorized")
    assert lab.scan(b"A:again")[1] == "pulse_active"
    for group, expected in [
        (b"BA", [b, a]), (b"AX", [a, None]), (b"XX", [None, None]),
        (b"ABC", [a, b, c]), (b"A?CX", [a, None, c, None]),
    ]:
        expected_reason = "no_authorized" if group == b"XX" else "pulse_active"
        assert lab.scan(group)[:2] == ("DENIED", expected_reason)
        preview = lab.admin(f"devices/{lab.device}/preview")
        summary = json.loads(preview.headers["X-Face-Results"])
        assert summary["count"] == len(expected) == len(json.loads(preview.headers["X-Face-Boxes"]))
        assert [f["person"] for f in summary["faces"]] == expected
        assert all(set(f) == {"reason", "person"} for f in summary["faces"])
    assert [f["reason"] for f in summary["faces"]] == ["permitted", "blurry", "permission_denied", "unknown"]
    assert lab.scan(b"no_face")[0] == "DENIED"
    lab.stop(ticket)
    assert lab.scan(b"A:back")[1] == "confirm_face"
    status, _, ticket = lab.scan(b"A:2")
    assert status == "GRANTED"
    assert lab.post(ACK, f"{ticket.request}\nstopped\n4000".encode()).is_success
    with lab.store.transaction() as db:
        db.executemany(
            "INSERT INTO events(device,boot,request,time,decision,reason) VALUES(?,?,?,?,'DENIED','no_face')",
            [(lab.device, lab.boot, str(i), now_ms()) for i in range(110)],
        )
    path = "access/events?device=webcam-demo"
    recent = lab.admin(path).json()
    assert recent and all(r["reason"] != "no_face" for r in recent)
    no_face = lab.admin(path + "&reason=no_face").json()
    assert len(no_face) == 100 and all(r["reason"] == "no_face" for r in no_face)
    older = lab.admin(path + "&before=" + str(no_face[-1]["id"])).json()
    grant = lab.admin(path + "&decision=GRANTED").json()
    assert len(grant) == 2 and all(g in older and g["execution"] == "stopped" for g in grant)
    assert lab.admin(path + "&until=" + str(grant[-1]["time"]) + "&decision=GRANTED").json() == []
    groups = lab.admin(path + f"&person={c}&reason=permission_denied").json()
    assert len(groups) == 2 and all(e["execution"] is None and e["person"] in (a, b) for e in groups)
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


def test_offline_gap_cannot_bypass_guard_or_resume_confirmation(lab):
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
    assert lab.scan(b"again")[1] == "pulse_active"


def allow_people(lab, *people):
    for person in people:
        assert lab.admin(f"people/{person}/permission", "PUT", dict(device=lab.device, allowed=True)).is_success


def test_presence_handoff_revocation_and_new_frames(lab):
    a, b, c, _ = register_group(lab)
    allow_people(lab, a, c)
    assert lab.scan(b"XAX?")[1] == "confirm_face"
    status, _, first = lab.scan(b"BXAC")
    assert status == "GRANTED"
    assert lab.scan(b"XC")[1] == "pulse_active"
    lab.stop(first)
    status, _, second = lab.scan(b"CX")
    assert status == "GRANTED"
    assert lab.admin("access/events").json()[0]["person"] == c
    assert lab.scan(b"CX:2")[1] == "pulse_active"
    assert lab.admin(f"people/{c}/permission", "PUT", dict(device=lab.device, allowed=False)).is_success
    lab.stop(second)
    assert lab.scan(b"CBX")[1] == "no_authorized"
    assert lab.scan(b"AX")[1] == "confirm_face"
    assert lab.scan(b"?X")[1] == "no_authorized"
    assert lab.scan(b"XA")[1] == "confirm_face"
    assert lab.scan(b"XBAX")[0] == "GRANTED"
    assert len(lab.admin("access/events?decision=GRANTED").json()) == 3


def test_no_regrant_without_stop_or_with_stale_evidence(lab):
    allow_people(lab, lab.enroll())
    assert lab.scan(b"one")[1] == "confirm_face"
    _, _, ticket = lab.scan(b"two")
    with lab.store.transaction() as db:
        db.execute("UPDATE events SET time=time-7000 WHERE request=?", (ticket.request,))
    assert lab.scan(b"three")[1] == "awaiting_stop"
    assert lab.scan(b"four")[1] == "awaiting_stop"
    lab.stop(ticket, ago=0)
    assert lab.scan(b"five")[1] == "cooldown"
    lab.stop(ticket)
    assert lab.scan(b"two")[1] == "duplicate_frame"
    assert lab.scan(b"six")[1] == "confirm_face"
    lab.app.state.started_at = now_ms() + 1
    assert lab.scan(b"seven")[1] == "confirm_face"


def test_scaled_alignment_requires_agreement_and_two_distinct_frames(lab, monkeypatch):
    physical_group(lab)

    def vec(a, b=0, sign=1):
        v = np.zeros(128, dtype="<f4")
        v[65], v[66], v[100] = a, b, sign * np.sqrt(1 - a*a - b*b)
        return v.tobytes()

    def scan(label, first, second):
        obs = Observation("face", first, ((10, 10, 180, 200),), (Probe("face", first),), 1, second)
        monkeypatch.setattr(lab.app.state.vision, "observe", lambda *args, **kwargs: obs)
        return lab.scan(label)[1]

    assert scan(b"below", vec(.56), vec(.59)) == "unknown"
    assert scan(b"other", vec(.56), vec(.1, .7)) == "unknown"
    assert scan(b"unclear", vec(.56), vec(.68, .64)) == "unknown"
    assert scan(b"disagree", vec(.56), vec(.72, sign=-1)) == "unknown"
    assert scan(b"remote", vec(.4), vec(.72)) == "unknown"
    assert scan(b"first", vec(.56), vec(.72)) == "confirm_face"
    assert scan(b"second", vec(.56), vec(.72)) == "authorized"


def test_same_identity_can_repeat_after_each_stop_but_never_overlap(lab):
    physical_group(lab)
    with lab.store.transaction() as db:
        db.execute("UPDATE devices SET held=1 WHERE id=?", (lab.device,))  # Upgrade from legacy latch.
    assert lab.scan(b"A:first")[1] == "confirm_face"
    status, _, ticket = lab.scan(b"A:start")
    for cycle in range(12):
        assert status == "GRANTED"
        assert feedback_scan(lab, f"A:active{cycle}".encode())[1] == "pulse_active"
        lab.stop(ticket, ago=400)
        assert feedback_scan(lab, f"A:back{cycle}".encode())[:3] == ("DENIED", "cooldown", "wait")
        assert lab.scan(b"no_face")[1] == "cooldown"
        lab.stop(ticket, ago=6100)
        status, reason, ticket = lab.scan(b"no_face")
        assert reason == "authorized_wait"
    lab.stop(ticket)
    assert lab.scan(b"no_face")[0] == "DENIED"
    assert len(lab.admin("access/events?decision=GRANTED").json()) == 13


def test_no_cross_identity_or_duplicate_grants_in_parallel(lab):
    a, b, *_ = register_group(lab)
    allow_people(lab, a, b)
    assert lab.scan(b"XA")[1] == "confirm_face"
    assert lab.scan(b"BX")[1] == "confirm_face"
    with ThreadPoolExecutor(max_workers=3) as pool:
        answers = list(pool.map(lab.scan, (b"AB:1", b"AB:2", b"AB:3")))
    assert [r[0] for r in answers].count("GRANTED") == 1
    assert lab.scan(b"no_face")[0] == "DENIED"


def test_expired_capture_and_preview_revalidation(lab):
    allow_people(lab, lab.enroll())
    assert lab.scan(b"recent")[1] == "confirm_face"
    path = f"/api/v1/devices/{lab.device}/preview"
    tag = lab.client.get(path).headers["ETag"]
    assert lab.client.get(path, headers={"If-None-Match": tag}).status_code == 304
    ticket = Ticket(lab.device, lab.boot, secrets.token_hex(16), secrets.token_hex(16), now_ms() - 2200)
    reply = lab.post(VERIFY, b"delayed", ticket)
    assert Pending(ticket).consume(lab.keys[lab.device], reply.text) == ("ERROR", "processing_timeout")
    assert lab.client.get(path, headers={"If-None-Match": tag}).status_code == 204
    assert lab.scan(b"return")[1] == "confirm_face"


def test_physical_overrun_blocks_later_grants(lab):
    lab.device = "door-kit"
    lab.scan(b"no_face")
    assert lab.admin("access/manual-unlock", "POST", dict(device=lab.device)).is_success
    _, _, ticket = lab.scan(b"no_face")
    assert lab.post(ACK, f"{ticket.request}\nstopped\n4001".encode()).is_success
    with lab.store.transaction() as db:
        db.execute("UPDATE events SET time=time-15000,stopped_at=stopped_at-13000")
    state = next(r for r in lab.admin("devices/health").json() if r["id"] == lab.device)
    assert state["guard"] == "pulse_overrun"
    assert lab.admin("access/manual-unlock", "POST", dict(device=lab.device)).status_code == 409


def feedback_scan(lab, body, camera_only=False):
    ticket = Ticket.new(lab.device, lab.boot)
    key = lab.keys[lab.device]
    headers = ticket.headers(key, VERIFY, body)
    headers["X-Door-Feedback"] = "1"
    if camera_only:
        headers["X-Door-Output"] = "disabled"
    reply = lab.post(VERIFY, body, ticket, headers)
    status, hint = Pending(ticket).consume(key, reply.text)
    reason, cue, interval = hint.split("|")
    assert 150 <= int(interval) <= 1000
    return status, reason, cue, ticket


def set_test_profile(db, device):
    from smartdoor.vision import revision
    db.execute("UPDATE devices SET profile=?,threshold=0.6,margin=0.1,calibration=? WHERE id=?",
               (PROFILE, json.dumps({"gallery_revision": revision(db)}), device))


def physical_group(lab):
    lab.device = "door-kit"
    a, b, c, d = register_group(lab)
    allow_people(lab, a, b, c)
    with lab.store.transaction() as db:
        set_test_profile(db, lab.device)
    return a, b, c, d


def test_one_pulse_for_group_and_new_visitor_without_clearing(lab):
    a, b, c, _ = physical_group(lab)
    assert feedback_scan(lab, b"XAB")[2] == "seen"
    status, reason, cue, ticket = feedback_scan(lab, b"BAX")
    assert (status, reason, cue) == ("GRANTED", "authorized", "none")
    lab.stop(ticket, ago=3000)
    assert feedback_scan(lab, b"A:only")[2] == "none"
    assert feedback_scan(lab, b"CAB")[2] == "wait"
    assert feedback_scan(lab, b"CBA")[2] == "tick3"
    assert feedback_scan(lab, b"AC")[2] == "none"
    lab.stop(ticket, ago=11000)
    assert feedback_scan(lab, b"AC:X")[0] == "GRANTED"
    assert lab.admin("access/events").json()[0]["person"] == a


@pytest.mark.parametrize("revoke", [True, False])
def test_wait_survives_lost_face_but_not_revocation(lab, revoke):
    _, _, c, _ = physical_group(lab)
    lab.scan(b"AB")
    ticket = lab.scan(b"AB:2")[2]
    lab.stop(ticket, ago=5000)
    assert lab.scan(b"CAB")[1] == "cooldown"
    assert feedback_scan(lab, b"CAB:2")[2] == "wait"
    if revoke:
        lab.admin(f"people/{c}/permission", "PUT", dict(device=lab.device, allowed=False))
    lab.stop(ticket, ago=11000)
    if revoke:
        assert lab.scan(b"CAB:3")[1] == "confirm_face"
    else:
        assert lab.scan(b"AB:3")[:2] == ("GRANTED", "authorized_wait")
        assert lab.scan(b"AB:4")[1] == "pulse_active"
    assert len(lab.admin("access/events?decision=GRANTED").json()) == (1 if revoke else 2)


def test_return_during_rest_after_leaving(lab):
    physical_group(lab)
    lab.scan(b"A:first")
    _, _, ticket = lab.scan(b"A:start")
    lab.stop(ticket, ago=3000)
    assert lab.scan(b"no_face")[1] == "no_face"
    assert feedback_scan(lab, b"A:back")[2] == "seen"
    assert feedback_scan(lab, b"A:next")[2] == "wait"
    assert lab.scan(b"?")[1] == "cooldown"
    lab.stop(ticket, ago=6200)
    assert lab.scan(b"X")[:2] == ("GRANTED", "authorized_wait")
    lab.boot = secrets.token_hex(16)
    assert lab.scan(b"A:boot")[0] == "DENIED"


def test_camera_only_feedback_never_starts_relay(lab):
    physical_group(lab)
    assert feedback_scan(lab, b"AX", True)[2] == "seen"
    assert feedback_scan(lab, b"AX:2", True)[:3] == ("DENIED", "camera_only", "none")
    assert lab.admin("access/events?decision=GRANTED").json() == []
    assert lab.scan(b"AX:3")[1] == "confirm_face"


def test_feedback_header_is_bound_to_signed_reply(lab):
    allow_people(lab, lab.enroll())
    ticket = Ticket.new(lab.device, lab.boot)
    key = lab.keys[lab.device]
    headers = ticket.headers(key, VERIFY, b"valid")
    headers["X-Door-Feedback"] = "1"
    reply = lab.post(VERIFY, b"valid", ticket, headers).text
    assert "confirm_face|seen|180" in reply
    with pytest.raises(ValueError, match="signature"):
        Pending(ticket).consume(key, reply.replace("seen", "open"))


def test_zone_skips_embedding_only_for_small_bystanders(tmp_path, monkeypatch):
    from types import SimpleNamespace

    vision = Vision(tmp_path)
    vision.activation_px = 105
    vision.detector = SimpleNamespace(landmark_rows=lambda _: [[0, 0, 90, 90], [100, 0, 120, 120]])
    calls = []
    monkeypatch.setattr(vision, "_probe", lambda *args: calls.append(1) or Probe("face", b"ok"))
    jpeg = cv2.imencode(".jpg", np.zeros((240, 320, 3), np.uint8))[1].tobytes()
    assert [p.reason for p in vision.observe(jpeg).probes] == ["small", "face"]
    assert len(calls) == 1


def waiting_group(lab):
    ids = physical_group(lab)
    lab.scan(b"A")
    status, _, first = lab.scan(b"A:start")
    assert status == "GRANTED"
    lab.stop(first, ago=300)
    assert feedback_scan(lab, b"ABC:1")[:3] == ("DENIED", "cooldown", "seen")
    assert feedback_scan(lab, b"ABC:2")[:3] == ("DENIED", "cooldown", "wait")
    return first, ids


def test_wait_signed_ticks_one_shared_pulse_and_preview(lab):
    first, _ = waiting_group(lab)
    summary = json.loads(lab.admin("devices/door-kit/preview").headers["X-Face-Results"])
    assert 0 < summary["wait_ms"] <= 6000
    for i, (ago, cue) in enumerate([(500, "none"), (1250, "tick5"), (2250, "tick4"), (3250, "tick3"), (3500, "none"),
                                    (4250, "tick2"), (5250, "tick1"), (5500, "none")]):
        lab.stop(first, ago=ago)
        assert feedback_scan(lab, f"CBA:test{i}".encode())[:3] == ("DENIED", "cooldown", cue)
    lab.stop(first, ago=10010)
    status, _, cue, second = feedback_scan(lab, b"ABC:end")
    assert (status, cue) == ("GRANTED", "none")
    lab.stop(second, ago=11000)
    assert lab.scan(b"ABC:still")[1] == "confirm_face"
    assert lab.scan(b"CB:still")[0] == "GRANTED"
    assert len(lab.admin("access/events?decision=GRANTED").json()) == 3


@pytest.mark.parametrize("interrupt", ["boot", "restart", "network", "enroll", "revoked", "camera_only"])
def test_wait_must_not_survive_interruption(lab, interrupt):
    first, (_, b, c, d) = waiting_group(lab)
    if interrupt == "restart":
        lab.app.state.continuity.clear()
        lab.app.state.feedback.clear()
    elif interrupt == "network":
        lab.stop(first, ago=11000)
        t = Ticket.new(lab.device, lab.boot)
        headers = t.headers(lab.keys[lab.device], VERIFY, b"BC:reset")
        headers["X-Door-Previous"] = "reset"
        reply = lab.post(VERIFY, b"BC:reset", t, headers)
        assert Pending(t).consume(lab.keys[lab.device], reply.text) == ("DENIED", "confirm_face")
        return
    elif interrupt == "enroll":
        lab.stop(first, ago=1500)  # Outside the five-second enrollment interlock.
        assert lab.admin("enrollments", "POST", dict(device=lab.device, person=d)).is_success
        assert lab.admin("enrollments/" + lab.device, "DELETE").is_success
    elif interrupt == "revoked":
        for p in (b, c):
            assert lab.admin(f"people/{p}/permission", "PUT", dict(device=lab.device, allowed=False)).is_success
        allow_people(lab, b, c)
    elif interrupt == "camera_only":
        assert feedback_scan(lab, b"BC:disabled", True)[2] == "none"
    elif interrupt != "boot":
        assert feedback_scan(lab, interrupt.encode())[2] == "none"
    lab.stop(first, ago=11000)
    if interrupt == "boot":
        lab.boot = secrets.token_hex(16)
    assert feedback_scan(lab, b"BC:after")[0] == "DENIED"
    assert len(lab.admin("access/events?decision=GRANTED").json()) == 1


def test_low_margin_not_labeled_or_permitted(lab):
    a, b, *_ = physical_group(lab)
    with lab.store.transaction() as db:
        db.execute("UPDATE templates SET vector=(SELECT vector FROM templates WHERE person=? LIMIT 1) WHERE person=?",
                   (a, b))
        set_test_profile(db, lab.device)
    assert lab.scan(b"A")[1] == "ambiguous"
    assert lab.scan(b"A:new")[1] == "ambiguous"
    assert lab.admin("access/events").json()[0]["faces"][0]["person"] is None


@pytest.mark.parametrize("operation", ["revoke", "cancel", "withdraw", "ack"])
def test_inference_does_not_lock_writer_or_use_old_state(lab, operation):
    from threading import Event

    person = lab.enroll()
    allow_people(lab, person)
    assert lab.scan(b"before")[1] == "confirm_face"
    if operation == "ack":
        grant = lab.scan(b"open")[2]
    if operation == "cancel":
        assert lab.admin("enrollments", "POST", dict(person=person, device=lab.device)).is_success
    entered, release = Event(), Event()

    class Paused(FixtureVision):
        def observe(self, body, *, enrolling=False):
            entered.set()
            assert release.wait(5)
            return super().observe(body, enrolling=enrolling)

    lab.app.state.vision = Paused()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(lab.scan, b"next")
        try:
            assert entered.wait(3)
            if operation == "revoke":
                assert lab.admin(f"people/{person}/permission", "PUT", dict(device=lab.device, allowed=False)).is_success
            elif operation == "cancel":
                assert lab.admin("enrollments/" + lab.device, "DELETE").is_success
            elif operation == "withdraw":
                assert lab.admin(f"people/{person}", "PUT", dict(code="A", name="An", consent=False)).is_success
                assert lab.app.state.gallery == {}
            else:
                assert lab.post(ACK, f"{grant.request}\nstopped\n1990".encode()).is_success
        finally:
            release.set()
        status, reason, _ = pending.result()
    assert status != "GRANTED"
    if operation in ("cancel", "withdraw"):
        assert reason == "context_changed"
        assert lab.admin("devices/webcam-demo/preview").status_code == 204
    elif operation == "revoke":
        assert reason == "permission_denied"
    else:
        assert lab.admin("access/events?decision=GRANTED").json()[0]["execution"] == "stopped"


def test_draft_consistency_near_duplicates_and_conflicting_profile(lab):
    lab.app.state.vision = GroupVision()
    for name in "AB":
        person = lab.admin("people", "POST", dict(code=name, name=name, consent=True)).json()["id"]
        assert lab.admin("enrollments", "POST", dict(device=lab.device, person=person)).is_success
        if name == "B":
            assert lab.scan(b"A:conflict")[1] == "identity_conflict"
        assert lab.scan(f"{name}:0".encode())[1] == "sample_collected"
        # Same embedding but a distinct message, followed by an unrelated face.
        assert lab.scan(f"{name}:0 ".encode())[1] == "duplicate_sample"
        assert lab.scan(b"X:new")[1] == "inconsistent_sample"
        for i in range(1, 5):
            expected = "enrollment_complete" if i == 4 else "sample_collected"
            assert lab.scan(f"{name}:{i}".encode())[1] == expected
    assert lab.admin("enrollments", "POST", dict(device=lab.device, person=person)).is_success
    assert lab.scan(b"X:changed")[1] == "inconsistent_sample"
    with lab.store.transaction() as db:
        db.execute("UPDATE enrollments SET expires=0")
    assert lab.scan(b"B:last")[1] == "permission_denied"
    assert all(p["samples"] == 5 for p in lab.admin("people").json())


def test_gallery_cache_rolls_over_and_calibration_can_be_restored(lab):
    from smartdoor.evaluate import change_calibration

    physical_group(lab)
    assert lab.scan(b"A:one")[1] == "confirm_face"
    cache = lab.app.state.gallery
    old = next(iter(cache.values()))
    assert lab.scan(b"B:two")[1] == "confirm_face"
    assert next(iter(cache.values())) is old
    change_calibration(lab.store, lab.device, False)
    assert lab.scan(b"B:three")[1] == "calibration_required"
    change_calibration(lab.store, lab.device, True)
    assert lab.scan(b"B:four")[1] == "confirm_face"
    with lab.store.transaction() as db:
        db.execute("UPDATE templates SET vector=vector WHERE id=(SELECT MAX(id) FROM templates)")
    assert lab.scan(b"B:five")[1] == "calibration_required"
    assert next(iter(cache.values())) is not old
    with pytest.raises(ValueError):
        change_calibration(lab.store, lab.device, True)


def test_manual_camera_only_and_wait_health(lab):
    lab.device = "door-kit"
    feedback_scan(lab, b"no_face", True)
    health = next(d for d in lab.admin("devices/health").json() if d["id"] == lab.device)
    assert health["camera_only"] and health["online"]
    assert lab.admin("access/manual-unlock", "POST", dict(device=lab.device)).status_code == 409
    assert lab.admin("devices/door-kit/preview").headers["X-Preview-TTL"]
    lab.app.state.preview.clear()
    # A cleared preview is not a lost camera while authenticated frames
    # (the last_seen heartbeat) are still recent.
    health = next(d for d in lab.admin("devices/health").json() if d["id"] == lab.device)
    assert health["online"] and health["link"] == "live"
    with lab.store.transaction() as db:
        db.execute("UPDATE devices SET last_seen=? WHERE id=?", (now_ms() - 11000, lab.device))
    health = next(d for d in lab.admin("devices/health").json() if d["id"] == lab.device)
    assert not health["online"] and health["link"] == "offline"


@pytest.mark.parametrize("failure,code", [("disconnect", 499), ("timeout", 408), ("partial", 400)])
def test_missing_upload_never_enters_verification(lab, failure, code):
    import asyncio
    from fastapi import Request, HTTPException
    from smartdoor.access import bounded_body

    pieces = iter([{"type": "http.request", "body": b"half", "more_body": failure != "partial"},
                   {"type": "http.disconnect"}])

    async def receive():
        item = next(pieces)
        if item["type"] == "http.disconnect" and failure == "timeout":
            raise TimeoutError
        return item

    scope = dict(type="http", path=VERIFY, app=lab.app, headers=[(b"content-length", b"8")])
    with pytest.raises(HTTPException) as exc:
        asyncio.run(bounded_body(Request(scope, receive)))
    assert exc.value.status_code == code
    assert scope["timing"]["size"] == 4 and scope["timing"]["chunks"] == 1
    if code in (499, 408):
        assert exc.value.headers["Connection"] == "close"
    assert lab.app.state.transport[exc.value.detail] == 1
    assert lab.admin("access/events").json() == [] and not lab.app.state.preview


def test_live_slow_offline_and_snapshot_clock(lab, monkeypatch):
    lab.device = "door-kit"
    lab.scan(b"no_face")
    snap = lab.app.state.preview[lab.device]
    clock = [snap[0]]

    class Updated(dict):
        def get(self, key, default=None):
            if key == lab.device:
                clock[0] = max(clock[0], snap[0]+5)
                return (snap[0]+5, *snap[1:])
            return super().get(key, default)

    lab.app.state.preview = Updated(lab.app.state.preview)
    monkeypatch.setattr("smartdoor.access.now_ms", lambda: clock[0])
    for offset, link in [(0, "live"), (1504, "live"), (1505, "slow"), (3504, "slow"),
                         (3505, "slow"), (4800, "slow"), (11000, "offline")]:
        clock[0] = snap[0]+offset
        row = next(d for d in lab.admin("devices/health").json() if d["id"] == lab.device)
        fresh = offset < 3505
        assert row["link"] == link and row["online"] == fresh
        preview = lab.admin("devices/door-kit/preview")
        assert preview.status_code == (200 if fresh else 204)
        assert ("x-preview-stale" in preview.headers) == (not fresh and link == "slow")
        if not fresh:
            assert lab.admin("access/manual-unlock", "POST", dict(device=lab.device)).status_code == 409


@pytest.mark.parametrize("loss", [b"no_face", b"?", b"X", b"D", b"ABC:2", b"ai_unavailable"])
def test_signed_wait_survives_visual_loss_only(lab, loss):
    first, _ = waiting_group(lab)
    key = lab.keys[lab.device]

    def scan(body):
        t = Ticket.new(lab.device, lab.boot)
        headers = t.headers(key, VERIFY, body)
        headers["X-Door-Feedback"] = "2"
        text = lab.post(VERIFY, body, t, headers).text
        status, reason = Pending(t).consume(key, text)
        assert status == "DENIED"
        fields = reason.split("|")
        with pytest.raises(ValueError, match="signature"):
            Pending(t).consume(key, text.replace(reason, reason + "1"))
        return int(fields[-1])

    end = scan(b"BC:renew")
    assert 0 < end-now_ms() <= 6000
    assert scan(b"BC:renew2") == end
    assert scan(loss) == end
    lab.stop(first, ago=6100)
    status, reason, ticket = lab.scan(loss)
    assert (status, reason) == ("GRANTED", "authorized_wait")
    assert lab.scan(b"no_face")[0] == "DENIED"
    lab.stop(ticket)
    assert lab.scan(b"BC:return")[1] == "confirm_face"
    assert len(lab.admin("access/events?decision=GRANTED").json()) == 2


def test_recover_calibration_alone_reuses_previous_threshold(lab, tmp_path):
    lab.device = "door-kit"
    person = lab.enroll()
    lab.clear()
    lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True})
    a, b = lab.scan(b"sample"), lab.scan(b"stranger")
    c, d = lab.scan(b"known-next"), lab.scan(b"stranger-next")
    manifest = tmp_path / "labels.csv"
    manifest.write_text(
        "request,expected_code,session\n"
        f"{a[2].request},A,visit1\n{b[2].request},UNKNOWN,visit1\n"
        f"{c[2].request},A,visit2\n{d[2].request},UNKNOWN,visit2\n", encoding="utf-8"
    )
    first = calibrate(lab.store, lab.device, manifest, True)
    # Simulate re-enrollment under an old backend: gallery changes, calibration stale.
    with lab.store.transaction() as db:
        db.execute(
            "INSERT INTO templates(person,profile,vector) SELECT person,profile,vector FROM templates LIMIT 1"
        )
    e, f = lab.scan(b"owner-alone-1"), lab.scan(b"owner-alone-2")
    assert e[1] == f[1] == "calibration_required"
    recovery = tmp_path / "labels-owner.csv"
    recovery.write_text(
        f"request,expected_code,session\n{e[2].request},A,alone1\n{f[2].request},A,alone2\n", encoding="utf-8"
    )
    with pytest.raises(ValueError):
        calibrate(lab.store, lab.device, recovery, True)
    report = calibrate(lab.store, lab.device, recovery, True, reuse_previous=True)
    assert report["threshold"] == first["threshold"] and report["margin"] == first["margin"]
    assert report["recovery"]["reused_from_gallery_revision"] == first["gallery_revision"]
    assert report["need_more_sessions"] == []
    with lab.store.transaction(False) as db:
        assert db.execute(
            "SELECT COUNT(*) FROM audit WHERE action='recover_calibration'"
        ).fetchone()[0] == 1
    assert lab.scan(b"sample")[1] != "calibration_required"


def test_auto_calibration_recovers_stale_without_button(lab):
    from smartdoor.enrollment import auto_recover_calibration
    from smartdoor.vision import calibration_state, revision
    lab.device = "door-kit"
    lab.enroll()
    with lab.store.transaction() as db:
        _full_calibration(db, lab.device)
        second = db.execute("INSERT INTO people(code,name,consent) VALUES('B','Binh',1)").lastrowid
        vector = np.zeros(128, dtype="<f4")
        vector[1] = 1
        for _ in range(5):
            db.execute("INSERT INTO templates(person,profile,vector) VALUES(?,?,?)",
                       (second, PROFILE, vector.tobytes()))
        device = db.execute("SELECT * FROM devices WHERE id=?", (lab.device,)).fetchone()
        assert calibration_state(device, revision(db)) == "stale"
        assert auto_recover_calibration(db) == [lab.device]
        device = db.execute("SELECT * FROM devices WHERE id=?", (lab.device,)).fetchone()
        assert calibration_state(device, revision(db)) == "current"
        assert json.loads(device["calibration"])["transfer_mode"] == "auto_reuse_previous"
        assert device["threshold"] == 0.72 and device["margin"] == 0.2
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='recover_calibration_auto'").fetchone()[0] == 1
    lab.clear()
    assert lab.scan(b"sample")[1] != "calibration_required"


def test_auto_calibration_stays_blocked_when_profiles_too_similar(lab):
    from smartdoor.enrollment import auto_recover_calibration
    from smartdoor.vision import calibration_state, revision
    lab.device = "door-kit"
    lab.enroll()
    with lab.store.transaction() as db:
        _full_calibration(db, lab.device)
        # Second person with identical templates: separation check must fail.
        second = db.execute("INSERT INTO people(code,name,consent) VALUES('B','Binh',1)").lastrowid
        for row in db.execute("SELECT vector FROM templates").fetchall():
            db.execute("INSERT INTO templates(person,profile,vector) VALUES(?,?,?)",
                       (second, PROFILE, row[0]))
        assert auto_recover_calibration(db) == []
        device = db.execute("SELECT * FROM devices WHERE id=?", (lab.device,)).fetchone()
        assert calibration_state(device, revision(db)) == "stale"


def test_history_categories_and_open_counts(lab):
    person = lab.enroll()
    lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True})
    lab.clear()
    lab.scan(b"first")
    lab.scan(b"sample")  # confirm -> GRANTED
    lab.clear()
    lab.scan(b"stranger")       # DENIED unknown
    summary = lab.admin(f"access/events/summary?device={lab.device}").json()
    assert summary["success"] >= 1 and summary["failed"] >= 1
    assert summary["all"] == summary["success"] + summary["failed"]
    opens = {o["person"]: o["count"] for o in summary["opens_by_person"]}
    assert opens.get(person, 0) >= 1
    success = lab.admin(f"access/events?device={lab.device}&category=success").json()
    failed = lab.admin(f"access/events?device={lab.device}&category=failed").json()
    assert success and all(e["decision"] == "GRANTED" for e in success)
    assert failed and all(e["decision"] != "GRANTED" for e in failed)
    assert lab.admin(f"access/events?device={lab.device}&category=bogus").status_code == 422


def test_history_search_sort_pagination(lab):
    person = lab.enroll()
    lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True})
    lab.clear()
    lab.scan(b"first")
    lab.scan(b"sample")
    lab.clear()
    lab.scan(b"stranger")
    base = f"access/events?device={lab.device}"
    found = lab.admin(base + "&q=An").json()
    assert found and all(e["name"] == "An" or any(f["name"] == "An" for f in e["faces"]) for e in found)
    summary = lab.admin(f"access/events/summary?device={lab.device}&q=An").json()
    assert summary["all"] == summary["success"] + summary["failed"] >= 1
    by_result = lab.admin(base + "&sort=result").json()
    decisions = [e["decision"] for e in by_result]
    assert decisions == sorted(decisions, key=lambda d: d != "GRANTED")
    by_time = lab.admin(base + "&sort=time_asc").json()
    assert [e["id"] for e in by_time] == sorted(e["id"] for e in by_time)
    page1 = lab.admin(base + "&limit=2&offset=0").json()
    page2 = lab.admin(base + "&limit=2&offset=2").json()
    assert page1 and page2 and not ({e["id"] for e in page1} & {e["id"] for e in page2})
    assert lab.admin(base + "&sort=bogus").status_code == 422


def test_history_visits_group_frames_and_accent_search(lab):
    person = lab.enroll()
    lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True})
    lab.clear()
    lab.scan(b"first")
    lab.scan(b"sample")
    lab.scan(b"sample")
    lab.clear()
    lab.scan(b"stranger")
    lab.scan(b"stranger")
    data = lab.admin(f"access/visits?device={lab.device}").json()
    assert data["counts"]["all"] == data["counts"]["success"] + data["counts"]["failed"]
    assert data["counts"]["success"] == 1 and data["counts"]["failed"] == 1
    found = lab.admin(f"access/visits?device={lab.device}&q=An").json()
    assert found["rows"] and all(any(p["name"] == "An" for p in r["people"]) for r in found["rows"])


def test_audit_search_consent_duplicate_delete_suspend(lab):
    person = lab.enroll()
    lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True})
    lab.clear()
    lab.scan(b"first")
    lab.scan(b"sample")
    lab.clear()
    lab.scan(b"stranger")
    stranger = lab.admin(f"access/visits?device={lab.device}&q=nguoi%20la").json()
    assert stranger["rows"] and all(r["cause"] == "unknown" for r in stranger["rows"])
    assert lab.admin("people", "POST", {"code": "x1", "name": "X", "consent": False}).status_code == 422
    assert lab.admin("people", "POST", {"code": "x2", "name": "An", "consent": True}).status_code == 409
    assert lab.admin(f"people/{person}/suspend", "POST").status_code == 200
    assert lab.admin("people").json()[0]["devices"] == []
    with lab.store.transaction(False) as db:
        assert db.execute("SELECT count(*) FROM events WHERE candidate=?", (person,)).fetchone()[0]
    assert lab.admin(f"people/{person}", "DELETE").status_code == 200
    assert lab.admin("people").json() == []
    with lab.store.transaction(False) as db:
        assert db.execute("SELECT count(*) FROM events WHERE person=? OR candidate=?",
                          (person, person)).fetchone()[0] == 0

def test_pause_unlock_recognition_validation_and_resume(lab):
    person = lab.enroll()
    lab.clear()
    assert lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True}).is_success
    # Validation
    for body in ({"mode":"unlock","duration_value":0,"unit":"minute"},
                 {"mode":"unlock","duration_value":169,"unit":"hour"},
                 {"mode":"unlock","duration_value":5,"unit":"day"},
                 {"mode":"unlock","duration_value":5,"unit":"minute","until_reenabled":True},
                 {"mode":"bad","duration_value":5,"unit":"minute"}):
        assert lab.admin(f"devices/{lab.device}/pause", "POST", body).status_code == 422
    r = lab.admin(f"devices/{lab.device}/pause", "POST", {"mode":"unlock","duration_value":5,"unit":"minute"})
    assert r.is_success and r.json()["pause"]["mode"] == "unlock"
    assert lab.scan(b"sample")[:2] == ("DENIED", "paused_unlock")
    assert lab.admin("access/manual-unlock", "POST", {"device": lab.device}).status_code == 409
    health = next(d for d in lab.admin("devices/health").json() if d["id"] == lab.device)
    assert health["pause"]["mode"] == "unlock" and health["pause"]["remaining_ms"] > 0
    # Enrollment allowed while only unlock paused
    assert lab.admin("enrollments", "POST", {"device": lab.device, "person": person}).is_success
    assert lab.admin("enrollments/" + lab.device, "DELETE").is_success
    # Switch to recognition pause until reenabled
    r = lab.admin(f"devices/{lab.device}/pause", "POST", {"mode":"recognition","until_reenabled":True})
    assert r.is_success and r.json()["pause"]["until"] is None
    assert lab.scan(b"sample")[:2] == ("DENIED", "paused_recognition")
    assert lab.admin("enrollments", "POST", {"device": lab.device, "person": person}).status_code == 409
    # Resume does not auto-open; fresh frames can grant after confirmation
    assert lab.admin(f"devices/{lab.device}/pause", "DELETE").is_success
    lab.clear()
    assert lab.scan(b"first")[1] == "confirm_face"
    assert lab.scan(b"second")[:2] == ("GRANTED", "authorized")

def test_pause_expires_without_auto_open(lab):
    person = lab.enroll()
    lab.clear()
    lab.admin(f"people/{person}/permission", "PUT", {"device": lab.device, "allowed": True})
    assert lab.admin(f"devices/{lab.device}/pause", "POST", {"mode":"unlock","duration_value":1,"unit":"minute"}).is_success
    with lab.store.transaction() as db:
        db.execute("UPDATE devices SET pause_until=? WHERE id=?", (now_ms()-1, lab.device))
    assert lab.scan(b"first")[1] == "confirm_face"
    with lab.store.transaction(False) as db:
        assert db.execute("SELECT pause_mode FROM devices WHERE id=?", (lab.device,)).fetchone()[0] is None
        assert db.execute("SELECT 1 FROM audit WHERE action='pause_expired'").fetchone()
