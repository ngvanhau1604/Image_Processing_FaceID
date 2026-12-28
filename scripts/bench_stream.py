"""Replay three controlled scenes with real CPU models. No device or personal data."""
import inspect
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np
import psutil

from smartdoor.storage import data_directory
from smartdoor.vision import Vision

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from smartdoor_drawings import drawing


def main():
    cv2.setNumThreads(2)
    vision = Vision(data_directory() / "models")
    vision.load()
    face = cv2.imdecode(np.frombuffer(drawing(), np.uint8), cv2.IMREAD_COLOR)
    mixed = np.hstack([face, np.pad(np.rot90(face), ((20, 20), (0, 0), (0, 0)))])
    one = np.pad(face, ((60, 60), (160, 160), (0, 0)), constant_values=130)
    process = psutil.Process()
    for name, frame in [("idle", np.full_like(one, 140)), ("one", one), ("mixed", mixed)]:
        jpeg = cv2.imencode(".jpg", frame)[1].tobytes()
        kwargs = {"stream": name} if "stream" in inspect.signature(vision.observe).parameters else {}
        for _ in range(3):
            vision.observe(jpeg, **kwargs)
        cpu, wall = time.process_time(), time.perf_counter()
        metrics, counts = defaultdict(list), Counter()
        for _ in range(30):
            start = time.perf_counter()
            obs = vision.observe(jpeg, metrics, **kwargs)
            counts[obs.count] += 1
            metrics["total_ms"].append((time.perf_counter() - start) * 1000)
        print(name, counts, "CPU %", round(100*(time.process_time()-cpu)/(time.perf_counter()-wall)),
              "RSS MB", round(process.memory_info().rss/1e6, 1),
              "p50/p95", {k: np.percentile(x, [50, 95]).round(2).tolist() for k, x in metrics.items()})


if __name__ == "__main__":
    main()
