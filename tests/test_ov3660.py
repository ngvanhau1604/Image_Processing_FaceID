"""Exercise the capture CLI over HTTP, raw JPEG persistence and session replay."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from smartdoor import capture
from smartdoor.replay import measure
from smartdoor.replay_report import comparison
from smartdoor.storage import data_directory
from smartdoor.vision import Vision
from smartdoor_drawings import drawing


def test_capture_resume_and_replay(tmp_path, monkeypatch, request):
    payload = [drawing(0, -10)]

    class Camera(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/capture"
            self.send_response(200)
            self.end_headers()
            self.wfile.write(payload[0])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Camera)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(capture, "data_directory", lambda: tmp_path)

    def collect(session, role, person, split):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "capture",
                f"127.0.0.1:{server.server_port}",
                "--session",
                session,
                "--role",
                role,
                "--person",
                person,
                "--split",
                split,
            ],
        )
        capture.main()

    try:
        collect("E1", "authorized", "P1", "enroll")
        collect("E1", "authorized", "P1", "enroll")
        root = tmp_path / "captures"
        manifest = root / "E1" / "frames.jsonl"
        frame = json.loads(manifest.read_text(encoding="utf-8"))
        assert (manifest.parent / frame["file"]).read_bytes() == payload[0]
        payload[0] = b"corrupt"
        with pytest.raises(SystemExit):
            collect("E1", "authorized", "P1", "enroll")
        assert len(manifest.read_text(encoding="utf-8").splitlines()) == 1
        for x in (-8, -6):
            payload[0] = drawing(0, x)
            collect("T1", "authorized", "P1", "test")
        for x in (-3, -1):
            payload[0] = drawing(1, x)
            collect("T2", "unknown", "U1", "test")
        if request.config.getoption("--run-door-browser"):
            vision = Vision(data_directory() / "models")
            vision.load()
            report = measure(root, vision, "test", 0.45, 0.06, 2, 5)
            report.update(max_side=640, detector_threshold=.9, preprocess="original", alignment="landmarks")
            (tmp_path / "replay-test-fixture.json").write_text(json.dumps(report), encoding="utf8")
            comparison(tmp_path)
            assert "<meter" in (tmp_path / "replay-comparison.html").read_text(encoding="utf8")
            assert report["counts"]["visits"] == 2
            assert report["counts"]["correct_grant"] == 1
            assert report["counts"]["wrong_grant"] == 0
            assert report["latency"]["embedding_ms"]["p95"] > 0
        collect("C2", "unknown", "U1", "cal")
        with pytest.raises(ValueError, match="Duplicate JPEG"):
            measure(root, None, "test", 0.45, 0.06, 2, 5)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
