"""Measure signed JPEG to signed response on loopback with disposable data."""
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


def main():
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
