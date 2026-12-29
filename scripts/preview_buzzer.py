"""Listen to the ESP32 cue definitions on Windows without connecting the board."""
import argparse
from pathlib import Path
import re
import time


def patterns():
    header = Path(__file__).resolve().parents[1] / "firmware" / "smart_door" / "buzzer.h"
    rows = re.findall(r'^\s*\{"(\w+)",\s*\{(.+)\}\},', header.read_text(encoding="utf8"), re.M)
    return {name: [(int(hz), int(ms)) for hz, ms in re.findall(r"\{(\d+),(\d+)\}", notes)]
            for name, notes in rows}


LABELS = {
    "seen": "Đã thấy mặt, giữ yên", "retry": "Điều chỉnh tư thế", "denied": "Không có quyền",
    "wait": "Đã nhận lượt, tiếp tục chờ", "tick3": "Còn 3 giây", "tick2": "Còn 2 giây",
    "tick1": "Còn 1 giây, chưa mở", "open": "Đã kích đầu ra", "closing": "Sắp ngắt",
    "offline": "Gián đoạn", "ready": "Đã kết nối", "begin": "Bắt đầu thu mẫu",
    "begin_sample": "Bắt đầu và nhận mẫu", "sample": "Đã nhận mẫu", "group": "Chỉ một người",
    "saved": "Đã lưu bộ mẫu", "timeout": "Hết phiên thu",
}


def main():
    cues = patterns()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cue", nargs="?", choices=[*cues, "all", "visit"], default="all")
    parser.add_argument("--list", action="store_true", help="Show frequencies and durations silently")
    args = parser.parse_args()
    visit = {"seen": 0, "wait": 1, "tick3": 3, "tick2": 4, "tick1": 5, "open": 6.2, "closing": 7.5}
    sequence = visit if args.cue == "visit" else cues if args.cue == "all" else [args.cue]
    start = time.monotonic()
    for name in sequence:
        notes = cues[name]
        if not args.list and args.cue == "visit":
            time.sleep(max(0, start + visit[name] - time.monotonic()))
        print(name, LABELS[name], " ".join(f"{hz}Hz/{ms}ms" for hz, ms in notes), flush=True)
        if args.list:
            continue
        import winsound
        for hz, ms in notes:
            if hz:
                winsound.Beep(hz, ms)
            else:
                time.sleep(ms / 1000)
        if args.cue != "visit":
            time.sleep(0.75)


if __name__ == "__main__":
    main()
