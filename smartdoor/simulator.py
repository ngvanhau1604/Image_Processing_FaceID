"""Webcam device with a simulated relay. Never drives hardware."""

import argparse
import json
import queue
import secrets
import threading
import time
from pathlib import Path

import cv2
import requests

from .protocol import ACK, VERIFY, PULSE, SIM_REST, Pending, Ticket
from .storage import data_directory


class Simulator:
    def __init__(self, url, config, ca=True):
        self.url = url.rstrip("/")
        self.device = config["device"]
        self.key = config["secret"]
        self.ca = ca
        self.interval = 0.3
        self.previous = "reset"
        self.boot = secrets.token_hex(16)
        self.http = {VERIFY: requests.Session(), ACK: requests.Session()}
        self.lock = threading.Lock()
        self.timer = None
        self.ready_at = 0.0
        self.acks = queue.Queue()
        self.worker = threading.Thread(target=self.deliver_acks, daemon=True)
        self.worker.start()

    def send(self, path, body, ticket):
        headers = ticket.headers(self.key, path, body)
        if path == VERIFY:
            headers["X-Door-Feedback"] = "1"
            headers["X-Door-Previous"] = self.previous
            self.previous = "reset"
        headers["Content-Type"] = "image/jpeg" if path == VERIFY else "text/plain"
        response = self.http[path].post(
            self.url + path, headers=headers, data=body, verify=self.ca, timeout=(2, 5), allow_redirects=False
        )
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}")
        return response.text

    def deliver_acks(self):
        while True:
            body = self.acks.get()
            try:
                if body is None:
                    return
                for attempt in range(3):
                    try:
                        self.send(ACK, body, Ticket.new(self.device, self.boot))
                        break
                    except (ValueError, requests.RequestException) as exc:
                        print("ACK", attempt + 1, str(exc))
                        if attempt < 2:
                            time.sleep(0.25 * (attempt + 1))
            finally:
                self.acks.task_done()

    def scan(self, jpeg, started):
        ticket = Ticket.new(self.device, self.boot)
        pending = Pending(ticket)
        decision, reason = pending.consume(self.key, self.send(VERIFY, jpeg, ticket))
        if decision != "ERROR":
            self.previous = ticket.request
        if "|" in reason:
            reason, cue, interval = reason.split("|")
            self.interval = max(0.15, min(1, int(interval) / 1000))
            if cue != "none" and decision == "DENIED":
                print(f"cue={cue} output=log_only", flush=True)
        latency = round((time.monotonic() - started) * 1000)
        print(f"{ticket.request} {decision} {reason} latency_ms={latency}", flush=True)
        if decision == "GRANTED":
            with self.lock:
                if self.timer is not None or time.monotonic() < self.ready_at:
                    raise ValueError("Relay đang chạy hoặc đang nghỉ, bỏ lệnh")
                start = time.monotonic()
                self.timer = threading.Timer(PULSE / 1000, self.stop, (ticket.request, start))
                self.timer.start()
                self.acks.put(f"{ticket.request}\nstarted\n0".encode())
                print("simulated_relay=ON cue=open output=log_only", flush=True)
        return decision, reason, latency

    def stop(self, request, start):
        with self.lock:
            # A virtual pulse expires at its deadline even if the OS delays this notification.
            notified = round((time.monotonic() - start) * 1000)
            self.ready_at = time.monotonic() + SIM_REST / 1000
            self.timer = None
            self.acks.put(f"{request}\nstopped\n{PULSE}".encode())
            print(f"simulated_relay=OFF virtual_ms={PULSE} callback_ms={notified}", flush=True)

    def close(self):
        with self.lock:
            timer = self.timer
        if timer:
            timer.join()
        self.acks.put(None)
        self.worker.join()
        for session in self.http.values():
            session.close()


def main():
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--esp", help="IP hoặc URL JPEG OV3660, dùng relay giả lập")
    parser.add_argument("--ca", type=Path)
    args = parser.parse_args()
    from urllib.parse import urlsplit

    target = urlsplit(args.url)
    if target.scheme != "https" and (
        target.scheme != "http" or target.hostname not in ("localhost", "127.0.0.1", "::1")
    ):
        parser.error("HTTPS required outside loopback")
    config = json.loads((data_directory() / "simulator.json").read_text(encoding="utf-8"))
    if args.esp:
        from .storage import Store
        store = Store(data_directory())
        with store.transaction() as db:
            db.execute("INSERT OR IGNORE INTO devices(id,simulated,secret) VALUES('esp-demo',1,?)",
                       (secrets.token_hex(32),))
            key = db.execute("SELECT secret FROM devices WHERE id='esp-demo' AND simulated=1").fetchone()
            if not key:
                raise ValueError("ESP demo requires a simulated device")
            config = {"device": "esp-demo", "secret": key[0]}
        store.engine.dispose()
    client = Simulator(args.url, config, str(args.ca) if args.ca else True)
    from .capture import endpoint, fetch
    url = endpoint(args.esp) if args.esp else None
    camera = None if url else cv2.VideoCapture(args.camera)
    session = requests.Session()
    try:
        if camera is not None and not camera.isOpened():
            raise RuntimeError("Không mở được webcam. Chọn lại --camera.")
        failures = 0
        while True:
            start = time.monotonic()
            try:
                if url:
                    jpeg, _, _ = fetch(session, url)
                else:
                    ok, frame = camera.read()
                    if not ok:
                        raise RuntimeError("Mất kết nối webcam")
                    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    if not ok:
                        raise ValueError("JPEG encode failed")
                    jpeg = encoded.tobytes()
                client.scan(jpeg, start)
                if failures:
                    print("Đã kết nối lại.", flush=True)
                failures = 0
            except (OSError, ValueError, requests.RequestException) as exc:
                if not failures:
                    print("Không cấp xung mới, thử kết nối lại:", exc, flush=True)
                failures = min(failures + 1, 4)
                time.sleep(min(3, 0.2 * 2**failures))
                continue
            time.sleep(max(0.01, client.interval - (time.monotonic() - start)))
    except KeyboardInterrupt:
        pass
    finally:
        session.close()
        if camera is not None:
            camera.release()
        client.close()


if __name__ == "__main__":
    main()
