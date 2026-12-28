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


def main():
    cues = patterns()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cue", nargs="?", choices=[*cues, "all"], default="all")
    parser.add_argument("--list", action="store_true", help="Show frequencies and durations silently")
    args = parser.parse_args()
    for name, notes in cues.items():
        if args.cue not in ("all", name):
            continue
        print(name, " ".join(f"{hz}Hz/{ms}ms" for hz, ms in notes), flush=True)
        if args.list:
            continue
        import winsound
        for hz, ms in notes:
            if hz:
                winsound.Beep(hz, ms)
            else:
                time.sleep(ms / 1000)
        time.sleep(0.75)


if __name__ == "__main__":
    main()
