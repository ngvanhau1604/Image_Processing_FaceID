"""One operator-delimited visit per CSV row. Does not send commands to a device."""
import argparse
import csv
import uuid

from .collect_calibration import latest_id
from .storage import Store, data_directory
from .evaluate import summarize


FIELDS = ("request", "scenario", "session", "condition", "expected_code", "recognized_code",
          "result", "pulse", "pulse_ms", "latency_ms", "bolt_opened", "open_ms", "evidence_ref", "auth_ms")


def visit(store, device, after, scenario, expected, session, condition):
    with store.transaction(False) as db:
        events = db.execute("""SELECT e.request,e.decision,e.reason,e.execution,e.pulse_ms,p.code
                               FROM events e LEFT JOIN people p ON p.id=e.person
                               WHERE e.device=? AND e.id>? ORDER BY e.id""", (device, after)).fetchall()
    if any(e["reason"] in {"manual", "sample_collected", "enrollment_complete", "identity_conflict", "duplicate_sample", "inconsistent_sample"} for e in events):
        raise ValueError("Lẫn mở thủ công hoặc đăng ký. Kiểm tra lại nhật ký.")
    grants = [e for e in events if e["decision"] == "GRANTED"]
    informative = [e for e in events if e["reason"] != "no_face"]
    final = grants[0] if grants else (informative or events or [None])[-1]
    row = dict.fromkeys(FIELDS, "")
    row.update(scenario=scenario, expected_code=expected, session=session, condition=condition,
               result=final["decision"] if final else "TIMEOUT",
               request=final["request"] if final else "timeout-" + uuid.uuid4().hex,
               recognized_code=(final["code"] or "") if final else "",
               pulse="unobserved", bolt_opened="unobserved")
    return row, grants


def append_visit(path, row, bench):
    summarize([row], bench=bench)
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if tuple(reader.fieldnames or ()) != FIELDS or any(r["request"] == row["request"] for r in reader):
                raise ValueError("CSV khác cấu trúc hoặc lượt bị trùng")
    with path.open("a", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS)
        if output.tell() == 0:
            writer.writeheader()
        writer.writerow(row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", default="door-kit")
    parser.add_argument("--session", required=True)
    parser.add_argument("--condition", required=True)
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--expected", required=True)
    args = parser.parse_args()
    folder = data_directory()
    store = Store(folder)
    with store.transaction(False) as db:
        device = db.execute("SELECT simulated FROM devices WHERE id=?", (args.device,)).fetchone()
    if not device:
        parser.error("Thiết bị chưa được tạo")
    bench = not device["simulated"]
    path = folder / f"trials-{args.device}.csv"
    while input("Khung trống. Enter bắt đầu một lượt, q để dừng: ").strip().lower() != "q":
        after = latest_id(store, args.device)
        input("Thực hiện đúng một lượt. Enter khi kết thúc hoặc đã hết thời gian: ")
        row, grants = visit(store, args.device, after, args.scenario, args.expected, args.session, args.condition)
        print(row["request"], row["result"], row["recognized_code"], "Số lệnh:", len(grants))
        for event in grants:
            print("ACK", event["request"], event["execution"], event["pulse_ms"])
        if len(grants) > 1:
            print("CẢNH BÁO nhiều lệnh trong một lượt. Kiểm tra từng lệnh trong nhật ký.")
            row["condition"] += f" | grants={len(grants)}"
        if row["result"] != "TIMEOUT":
            row["latency_ms"] = input("latency_ms đúng request trên Serial, Enter nếu chưa đo: ").strip()
        if bench:
            observed = input("Quan sát chốt mở? y/n, Enter nếu chưa quan sát: ").strip().lower()
            if observed in ("y", "n"):
                row["bolt_opened"] = "yes" if observed == "y" else "no"
                row["evidence_ref"] = input("Mã minh chứng: ").strip()
        append_visit(path, row, bench)
        print("Đã ghi một lượt vào", path)
        if len(grants) > 1 and bench:
            break


if __name__ == "__main__":
    main()
