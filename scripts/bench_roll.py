"""Offline VGA roll regression. Optional local scikit-image fixture, no file output."""

from collections import defaultdict
from time import perf_counter

import cv2
import numpy as np
from skimage import data

from smartdoor.storage import data_directory
from smartdoor.vision import Vision


def main():
    # Public sample supplied with scikit-image. No registration or access decisions.
    img = cv2.cvtColor(data.astronaut(), cv2.COLOR_RGB2BGR)
    angles = (0, 15, -15, 30, -30, 45, -45, 90, -90, 180)
    vision = Vision(data_directory() / "models")
    vision.load()
    reference = None
    results = defaultdict(list)
    for i in range(6):
        for a in angles:
            m = cv2.getRotationMatrix2D((224, 115), a, 1.5)
            m[:, 2] += (96 + i * 2, 125 - i)
            frame = cv2.warpAffine(img, m, (640, 480), borderValue=(115,) * 3)
            jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90 - i * 2])[
                1
            ].tobytes()
            start = perf_counter()
            obs = vision.observe(jpeg)
            ms = 1000 * (perf_counter() - start)
            score = None
            if obs.vector:
                v = np.frombuffer(obs.vector, "<f4")
                v = v / np.linalg.norm(v)
                if reference is None and not a:
                    reference = v
                if reference is not None:
                    score = float(v @ reference)
            if i:
                results[a].append((obs.reason, ms, score))
    print("angle | usable/5 | median ms | p95 ms | min cosine | failures")
    for a, rows in results.items():
        scores = [s for _, _, s in rows if s is not None]
        times = [t for _, t, _ in rows]
        print(
            a,
            len(scores),
            *np.round(np.percentile(times, [50, 95]), 1),
            round(min(scores), 3) if scores else "-",
            sorted({r for r, _, _ in rows if r != "face"}),
        )


if __name__ == "__main__":
    main()
