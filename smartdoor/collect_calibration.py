"""Label live calibration frames without copying request IDs or saving photos."""

import argparse
import csv
import time
import uuid

from .storage import Store, data_directory
from .vision import PROFILE, calibration_state, revision

FIELDS = ("request", "expected_code", "session")


def available_codes(store):
    with store.transaction(False) as db:
        return [r[0] for r in db.execute(
            """SELECT DISTINCT p.code FROM people p JOIN templates t ON t.person=p.id
               WHERE p.consent=1 AND t.profile=? ORDER BY p.code""", (PROFILE,)
        )]


def latest_id(store, device):
    with store.transaction(False) as db:
        return db.execute("SELECT COALESCE(MAX(id),0) FROM events WHERE device=?", (device,)).fetchone()[0]


def new_samples(store, device, after):
    with store.transaction(False) as db:
        return db.execute(
            """SELECT id,request,time FROM events
               WHERE device=? AND id>? AND reason='calibration_required'
               AND face_count=1 AND profile=? AND score IS NOT NULL
               ORDER BY id""", (device, after, PROFILE)
        ).fetchall()


def label_session(store, device, code, count, timeout=30):
    after = latest_id(store, device)
    deadline = time.monotonic() + timeout
    session = "cal-" + uuid.uuid4().hex[:12]
    rows = []
    last_time = None
    while len(rows) < count and time.monotonic() < deadline:
        for event in new_samples(store, device, after):
            after = event["id"]
            if last_time is not None and event["time"] - last_time < 1000:
                continue
            last_time = event["time"]
            rows.append(dict(request=event["request"], expected_code=code, session=session))
            print(f"Captured {len(rows)}/{count}", flush=True)
            if len(rows) == count:
                break
        if len(rows) < count:
            time.sleep(0.25)
    return rows


def save_labels(path, rows):
    if not rows:
        return
    existing = []
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if tuple(reader.fieldnames or ()) != FIELDS:
                raise ValueError("Existing labels.csv has a different header; keep it and use a separate session file")
            existing = list(reader)
    seen = {r["request"] for r in existing}
    if len({r["request"] for r in rows}) != len(rows) or any(r["request"] in seen for r in rows):
        raise ValueError("Duplicate request in calibration labels")
    with path.open("a", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        if not existing and path.stat().st_size == 0:
            writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", default="door-kit")
    parser.add_argument("--count", type=int, default=5, choices=range(1, 11))
    args = parser.parse_args()
    folder = data_directory()
    store = Store(folder)
    with store.transaction(False) as db:
        device = db.execute("SELECT * FROM devices WHERE id=?", (args.device,)).fetchone()
        version = revision(db)
    if not device or device["simulated"] or calibration_state(device, version) in ("current", "legacy"):
        parser.error("Use an uncalibrated real device")
    codes = available_codes(store)
    if not codes:
        parser.error("Enroll at least one consenting person first")
    print("Known profile codes:", ", ".join(codes))
    print("UNKNOWN = consenting person with no registered template. Never label a registered person UNKNOWN.")
    code = input("Actual subject code (or UNKNOWN): ").strip()
    if code not in codes and code != "UNKNOWN":
        parser.error("Unknown profile code")
    input("Only this subject in view, start when ready. Press Enter: ")
    rows = label_session(store, args.device, code, args.count)
    if rows:
        confirm = input(f"Confirm {len(rows)} labeled frames all belong to this subject? [y/N]: ").strip().lower()
        if confirm == "y":
            path = folder / f"labels-v{version}.csv"
            save_labels(path, rows)
            print("Labels saved:", path)
        else:
            print("Discarded this session")
    else:
        print("No eligible frame received. Check camera view, enrollment and device state.")


if __name__ == "__main__":
    main()
