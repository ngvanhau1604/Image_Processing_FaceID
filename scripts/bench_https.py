"""Measure signed JPEG to signed response on loopback with disposable data."""
import argparse
import socket
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
import requests
import uvicorn

from smartdoor.hardware import make_tls
from smartdoor.protocol import VERIFY, Pending, Ticket
from smartdoor.server import create_app
from smartdoor.setup import provision
from smartdoor.storage import Store, data_directory
from smartdoor.vision import Vision

sys.path.insert(0, str(Path.cwd() / "tests"))
from smartdoor_drawings import drawing


def poll_ui(client, url, stop, counts):
    """Deliberately overlap preview with history and health from another client."""
    with requests.Session() as ui:
        ui.trust_env = False
        ui.verify = client.verify
        api = url.removesuffix(VERIFY) + "/api/v1/"
        ui.post(api+"login", json=dict(username="fixture", password="disposable-fixture"), timeout=5).raise_for_status()
        tag = ""
        while not stop.wait(.4):
            response = ui.get(api+"devices/door-kit/preview", headers={"If-None-Match": tag}, timeout=5)
            response.raise_for_status()
            tag = response.headers.get("ETag", tag)
            counts["preview"] += 1
            if counts["preview"] % 5 == 0:
                health = ui.get(api+"devices/health", timeout=5)
                health.raise_for_status()
                counts[next(x["link"] for x in health.json() if x["id"] == "door-kit")] += 1
                ui.get(api+"access/events?device=door-kit&limit=26", timeout=5).raise_for_status()


class PacedJPEG:
    """Pace application writes on loopback, without simulating radio or TCP losses."""
    def __init__(self, jpeg, args):
        self.jpeg = jpeg
        self.rate = args.kib_s * 1024
        self.record = args.record

    def __len__(self):
        return len(self.jpeg)

    def __iter__(self):
        start = time.monotonic()
        for offset in range(0, len(self.jpeg), self.record):
            part = self.jpeg[offset:offset+self.record]
            due = start + (offset+len(part))/self.rate
            time.sleep(max(0, due-time.monotonic()))
            yield part


def load_test(app, client, url, key, args):
    from concurrent.futures import ThreadPoolExecutor
    from smartdoor.lan_ops import metrics
    # Same seeded VGA scene each run. OpenCV quality differs from OV3660 quantization.
    scene = np.random.default_rng(29).normal(128, 9, (480, 640)).astype(np.uint8)
    scene = cv2.cvtColor(scene, cv2.COLOR_GRAY2BGR)
    jpeg = cv2.imencode(".jpg", scene, [cv2.IMWRITE_JPEG_QUALITY, args.quality])[1].tobytes()
    stop = threading.Event()
    counts = Counter()
    elapsed = []
    start = time.monotonic()
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(poll_ui, client, url, stop, counts) if args.poll else None
        try:
            while time.monotonic()-start < args.seconds:
                began = time.monotonic()
                ticket = Ticket.new("door-kit", "a"*32)
                headers = ticket.headers(key, VERIFY, jpeg)
                headers["X-Door-Output"] = "disabled"
                body = PacedJPEG(jpeg, args) if args.kib_s else jpeg
                if args.reconnect:
                    headers["Connection"] = "close"
                response = client.post(url, data=body, headers=headers, timeout=5)
                response.raise_for_status()
                status, reason = Pending(ticket).consume(key, response.text)
                assert status != "GRANTED"
                elapsed.append((time.monotonic()-began)*1000)
                time.sleep(max(.01, (args.interval - elapsed[-1])/1000))
        finally:
            stop.set()
            if task:
                task.result()
    with app.state.store.transaction(False) as db:
        rows = db.execute("SELECT time,sent_at,reason,boot FROM events ORDER BY id").fetchall()
    print("seconds", round(time.monotonic()-start, 2), "bytes", len(jpeg), "UI", dict(counts),
          "HTTPS p50/p95", np.percentile(elapsed, [50, 95]).round(1), metrics(rows))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=0)
    parser.add_argument("--interval", type=int, default=600)
    parser.add_argument("--quality", type=int, default=47)
    parser.add_argument("--poll", action="store_true")
    parser.add_argument("--kib-s", type=int, default=0, help="Pace the HTTPS upload in KiB/s")
    parser.add_argument("--record", type=int, default=4096)
    parser.add_argument("--reconnect", action="store_true")
    args = parser.parse_args()
    if (args.kib_s < 0 or args.record < 1 or args.seconds < 0 or args.interval < 0
            or not 1 <= args.quality <= 100):
        parser.error("Invalid duration, interval, JPEG quality or pacing")
    cv2.setNumThreads(2)
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock, requests.Session() as client:
        root = Path(tmp)
        store = Store(root)
        provision(store, "fixture", "disposable-fixture")
        with store.transaction(False) as db:
            key = db.execute("SELECT secret FROM devices WHERE id='door-kit'").fetchone()[0]
        store.engine.dispose()
        make_tls(root, "127.0.0.1")
        app = create_app(root)
        tls = root / "tls"
        client.trust_env = False
        client.verify = str(tls / "ca.pem")
        sock.bind(("127.0.0.1", 0))
        url = f"https://127.0.0.1:{sock.getsockname()[1]}{VERIFY}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ssl_certfile=str(tls / "server.pem"),
                                               ssl_keyfile=str(tls / "server.key")))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert time.monotonic() < deadline and thread.is_alive()
                time.sleep(.02)
            app.state.vision = Vision(data_directory() / "models")
            app.state.vision.load()
            if args.seconds:
                return load_test(app, client, url, key, args)
            single = cv2.imdecode(np.frombuffer(drawing(), np.uint8), 1)
            single = np.pad(single, ((60, 60), (160, 160), (0, 0)), constant_values=130)
            for name, frame in (("idle", np.full_like(single, 140)), ("one", single)):
                jpeg = cv2.imencode(".jpg", frame)[1].tobytes()
                times, results = [], Counter()
                for i in range(33):
                    ticket = Ticket.new("door-kit", "a"*32)
                    pending = Pending(ticket)
                    headers = ticket.headers(key, VERIFY, jpeg)
                    headers["X-Door-Output"] = "disabled"
                    start = time.perf_counter()
                    response = client.post(url, data=jpeg, headers=headers, timeout=5)
                    response.raise_for_status()
                    status, reason = pending.consume(key, response.text)
                    assert status != "GRANTED"
                    if i >= 3:
                        times.append(1000 * (time.perf_counter() - start))
                        results[reason] += 1
                print(name, len(jpeg), results, "p50/p95 ms", np.percentile(times, [50, 95]).round(2))
        finally:
            server.should_exit = True
            thread.join(5)


if __name__ == "__main__":
    main()
