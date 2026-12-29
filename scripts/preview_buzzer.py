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
    "seen": "Đã thấy mặt, giữ yên", "retry": "Điều chỉnh tư thế", "denied": "Người lạ hoặc không có quyền",
    "wait": "Đã nhận lượt, tiếp tục chờ", "tick3": "Còn 3 giây", "tick2": "Còn 2 giây",
    "tick1": "Còn 1 giây, chưa mở", "open": "Đã kích đầu ra", "closing": "Sắp ngắt",
    "offline": "Gián đoạn", "tick5": "Còn 5 giây", "tick4": "Còn 4 giây", "begin": "Bắt đầu thu mẫu",
    "begin_sample": "Bắt đầu và nhận mẫu", "sample": "Đã nhận mẫu", "group": "Chỉ một người",
    "saved": "Đã lưu bộ mẫu", "timeout": "Hết phiên thu",
}


def visit_sequence(seconds):
    sequence = {"seen": 0}
    end = 1 + seconds
    if seconds:
        sequence["wait"] = 1
        for tick in range(min(5, seconds), 0, -1):
            sequence[f"tick{tick}"] = max(1.27, end - (0.38 if tick == 1 else tick))
    return sequence | {"open": end, "closing": end + 3.3}


def main():
    cues = patterns()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cue", nargs="?", choices=[*cues, "all", "visit"], default="all")
    parser.add_argument("--list", action="store_true", help="Show frequencies and durations silently")
    parser.add_argument("--seconds", type=int, choices=range(7), default=6)
    args = parser.parse_args()
    visit = visit_sequence(args.seconds)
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
