"""LAN checks, guarded certificate rotation and one Windows demo session."""
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter

import psutil
import requests
import uvicorn

from .hardware import make_tls
from .link_report import percentiles, report
from .lan_time import NTP_EPOCH, serve_once, timestamp, validate_lan
from .preflight import check
from .storage import ROOT, data_directory, now_ms


def probe_clock(host, port=123):
    packet = bytes([0x23])+bytes(39)+timestamp(time.time_ns())
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(.65)
        try:
            client.connect((host, port))
            client.send(packet)
            data = client.recv(512)
        except OSError:
            return False
    return (len(data) >= 48 and data[0] & 7 == 4 and data[0] >> 6 != 3 and 0 < data[1] < 16
            and data[24:32] == packet[-8:]
            and abs(int.from_bytes(data[40:44], "big") - NTP_EPOCH - time.time()) < 2)


def probe_web(root, address, port=8443):
    with requests.Session() as http:
        http.trust_env = False
        try:
            reply = http.get(f"https://{address}:{port}/", verify=str(root/"tls"/"ca.pem"),
                             timeout=2, allow_redirects=False)
            return reply.status_code == 200 and "/assets/app.js" in reply.text and 'id="device"' in reply.text
        except (requests.RequestException, OSError):
            return False


def header_path(root):
    return root/"firmware"/"smart_door"/"private_config.h"


def configured(root, host):
    header = header_path(root).read_text(encoding="utf8")
    for field, value in {"BASE_URL": f"https://{host}:8443", "NTP_HOST": host,
                         "TRUST_CA": (root/"tls"/"ca.pem").read_text(encoding="utf-8")}.items():
        if f'constexpr char {field}[] = {json.dumps(value)};' not in header:
            raise ValueError(f"{field} mismatch. Stop and use Network, then upload CameraOnly.")


def rotate_network(root, host, wifi=None):
    """Only modify network constants. Keep the old CA/key and full private header together."""
    header = header_path(root)
    old = header.read_text(encoding="utf8")
    backup = root/"backups"/(time.strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:8])
    backup.mkdir(parents=True, mode=0o700)
    shutil.copy2(header, backup/header.name)
    shutil.copytree(root/"tls", backup/"tls")
    print("Private backup", backup)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        stage = Path(temp)
        make_tls(stage, host)
        values = dict(BASE_URL=f"https://{host}:8443", NTP_HOST=host,
                      TRUST_CA=(stage/"tls"/"ca.pem").read_text(encoding="utf-8"))
        if wifi:
            values.update(WIFI_NAME=wifi[0], WIFI_PASS=wifi[1])
        for name, val in values.items():
            line = f"constexpr char {name}[] = {json.dumps(val, ensure_ascii=False)};"
            old, count = re.subn(rf'^constexpr char {name}\[\] = ".*";$', lambda _: line, old, flags=re.M)
            if count != 1:
                raise ValueError(f"Unexpected {name} declaration, aborted")
        new = header_path(stage)
        new.parent.mkdir(parents=True)
        new.write_text(old, encoding="utf8")
        configured(stage, host)
        files = [Path("tls")/n for n in ("ca.pem", "server.pem", "server.key")]
        files.append(header.relative_to(root))
        changed = []
        try:
            for name in files:
                os.replace(stage/name, root/name)
                changed.append(name)
            configured(root, host)
        except BaseException:
            for name in reversed(changed):
                shutil.copy2(backup/(name if name.parts[0] == "tls" else header.name), root/name)
            raise
    return backup


def metrics(rows):
    gaps = [b[0]-a[0] for a, b in zip(rows, rows[1:]) if a[3] == b[3] and b[0] >= a[0]]
    elapsed = [at-sent for at, sent, _, _ in rows if sent is not None and at >= sent]

    return dict(frames=len(rows), span_ms=rows[-1][0]-rows[0][0] if rows else 0,
                boots=len({r[3] for r in rows}), max_gap_ms=max(gaps, default=None),
                processing_timeout=sum(r[2] == "processing_timeout" for r in rows),
                gap_ms_p50_p95=percentiles(gaps), sent_to_decision_ms_p50_p95=percentiles(elapsed),
                gaps_over_3500=sum(x > 3500 for x in gaps))


def serial_summary(path):
    if not path.is_file():
        return {}
    counts = Counter()
    with path.open("rb") as log:
        log.seek(max(0, path.stat().st_size-1_000_000))
        for line in log:
            match = re.search(rb"\b(status=-?\d+|audio_start=\w+|reason=transport_or_invalid_reply|pulse_ms=\d+)\b", line)
            if match:
                counts[match.group().decode("ascii")] += 1
    return dict(counts)


def status(root, host, stages=False):
    print("HTTPS", probe_web(root, host), "SNTP", probe_clock(host))
    with sqlite3.connect((root/"smartdoor.db").as_uri()+"?mode=ro", uri=True) as db:
        row = db.execute("SELECT time,reason,sent_at FROM events WHERE device='door-kit' ORDER BY id DESC LIMIT 1").fetchone()
        if row:
            print("door-kit last_event_ms_ago", now_ms()-row[0], "reason", row[1],
                  "sent_to_decision_ms", row[0]-row[2] if row[2] else "unknown")
        else:
            print("door-kit: no signed frame logged")
        end = now_ms()
        rows = db.execute("SELECT time,sent_at,reason,boot,request FROM events "
                          "WHERE device='door-kit' AND time>? AND time<=? ORDER BY id",
                          (end-900000, end)).fetchall()
        print("Last 15 min", metrics([r[:4] for r in rows]))
        if stages:
            for name, values in report(root, [(r[0], r[3], r[4]) for r in rows], end).items():
                print(name, values)
        print("Serial tail (up to 1 MB)", serial_summary(root/"serial.log"))
    configured(root, host)


def windows_rules(mode, root, host, token):
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                    str(ROOT/"scripts"/"lan_rules.ps1"), mode, str(root), host, token], check=True)


@contextmanager
def clock(host, network, port=123):
    stop = threading.Event()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            udp.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        udp.bind((host, port))
        udp.settimeout(.25)
        start = time.time_ns()

        def respond():
            while not stop.is_set():
                try:
                    serve_once(udp, network, start)
                except (TimeoutError, ConnectionResetError):
                    pass
        thread = threading.Thread(target=respond, daemon=True)
        thread.start()
        try:
            yield udp.getsockname()[1]
        finally:
            stop.set()
            thread.join(1)


@contextmanager
def backend(root, host, port=8443):
    tls = root/"tls"
    server = uvicorn.Server(uvicorn.Config(
        "smartdoor.server:app", host=host, port=port, proxy_headers=False,
        ssl_certfile=str(tls/"server.pem"), ssl_keyfile=str(tls/"server.key"), access_log=False,
        log_level="warning"
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic()+20
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("HTTPS startup failed. Check TCP port and TLS.")
            time.sleep(.1)
        yield server
    finally:
        server.should_exit = True
        thread.join(6)


def run(root, host, network, owner, token):
    configured(root, host)
    reuse = probe_web(root, host)
    if not reuse:
        check(root, host)
    reuse_ntp = probe_clock(host)
    with ExitStack() as resources:
        resources.callback(windows_rules, "Restore", root, host, token)
        windows_rules("Reuse" if reuse_ntp else "Start", root, host, token)
        if not reuse_ntp:
            resources.enter_context(clock(host, network))
        if not reuse:
            resources.enter_context(backend(root, host))
        if not probe_web(root, host) or not probe_clock(host):
            raise RuntimeError("HTTPS or SNTP did not answer correctly")
        print(f"HTTPS and SNTP verified, reused backend={reuse}, reused clock={reuse_ntp}")
        ready = root/(token+".ready")
        resources.callback(ready.unlink, missing_ok=True)
        ready.touch()
        next_probe = time.monotonic()+15
        while owner.is_running() and not (root/(token+".stop")).exists():
            if time.monotonic() >= next_probe:
                print("HTTPS", probe_web(root, host), "SNTP", probe_clock(host))
                next_probe = time.monotonic()+15
            time.sleep(.35)


def rotate_logs(root, limit=10_000_000, keep=3):
    """Rotate oversized session logs at startup; never touch the database."""
    for name in ("lan.log", "serial.log"):
        path = root / name
        try:
            if not path.is_file() or path.stat().st_size <= limit:
                continue
            for index in range(keep - 1, 0, -1):
                older = root / f"{name}.{index}"
                if older.exists():
                    older.replace(root / f"{name}.{index + 1}")
            path.replace(root / f"{name}.1")
        except OSError:
            continue


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["run", "network", "check"])
    parser.add_argument("address")
    parser.add_argument("prefix", type=int)
    parser.add_argument("--owner", type=int)
    parser.add_argument("--token")
    parser.add_argument("--wifi", action="store_true")
    parser.add_argument("--stages", action="store_true")
    args = parser.parse_args()
    host = args.address
    _, subnet = validate_lan(host, f"{host}/{args.prefix}")
    root = data_directory()
    if args.mode == "check":
        status(root, host, args.stages)
    elif args.mode == "network":
        if probe_web(root, host):
            raise RuntimeError("Stop HTTPS before updating network settings")
        wifi = None
        if args.wifi:
            import getpass
            wifi = (input("SSID: "), getpass.getpass("Wi-Fi password: "))
        rotate_network(root, host, wifi)
    else:
        if not re.fullmatch("[a-f0-9]{32}", args.token or ""):
            parser.error("Invalid session ID")
        owner = psutil.Process(args.owner)
        rotate_logs(root)
        with (root/"lan.log").open("a", encoding="utf8", buffering=1) as log:
            sys.stdout = sys.stderr = log
            try:
                print(time.ctime(), "session", args.token)
                run(root, host, subnet, owner, args.token)
            except Exception:
                import traceback
                traceback.print_exc()
                raise SystemExit(1)
            finally:
                sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__


if __name__ == "__main__":
    main()
