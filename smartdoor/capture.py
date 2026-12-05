"""Collect original OV3660 JPEGs from the verified GĐ2 snapshot endpoint."""

import argparse
import hashlib
import json
import re
import time
from io import BytesIO
from urllib.parse import urlsplit

import requests
from PIL import Image

from .storage import data_directory
from .vision import MAX_BYTES


def endpoint(address):
    url = urlsplit(address if "://" in address else "http://" + address)
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.username
        or url.password
    ):
        raise ValueError("Địa chỉ camera không hợp lệ")
    return url._replace(path=url.path if url.path.strip("/") else "/capture").geturl()


def fetch(client, url):
    start = time.perf_counter()
    with client.get(
        url, stream=True, timeout=(2, 3), allow_redirects=False
    ) as response:
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}")
        raw = bytearray()
        for part in response.iter_content(16384):
            raw.extend(part)
            if len(raw) > MAX_BYTES or time.perf_counter() - start > 4:
                raise ValueError("Ảnh quá lớn hoặc quá hạn")
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    with Image.open(BytesIO(raw)) as image:
        if (
            image.format != "JPEG"
            or max(image.size) > 2048
            or min(image.size) < 32
            or raw[-2:] != b"\xff\xd9"
        ):
            raise ValueError("JPEG không hợp lệ")
        image.load()
        return bytes(raw), image.size, elapsed


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("address")
    p.add_argument("--preview", action="store_true")
    p.add_argument("--person")
    p.add_argument("--session")
    p.add_argument("--split", choices=["enroll", "cal", "test"])
    p.add_argument(
        "--role", choices=["authorized", "revoked", "unknown", "empty", "multiple"]
    )
    for label in ("distance", "angle", "light", "config"):
        p.add_argument("--" + label)
    p.add_argument("--count", type=int, default=1)
    p.add_argument("--interval", type=float, default=0.6)
    a = p.parse_args()
    if a.count < 1 or not 0 <= a.interval <= 60:
        p.error("Kiểm tra count và interval")
    url = endpoint(a.address)
    with requests.Session() as client:
        if a.preview:
            raw, size, ms = fetch(client, url)
            print(size, len(raw), ms, "ms")
            # OpenCV keeps the preview in memory.
            import cv2
            import numpy as np

            cv2.imshow(
                "OV3660 - press any key", cv2.imdecode(np.frombuffer(raw, np.uint8), 1)
            )
            cv2.waitKey(0)
            cv2.destroyAllWindows()
            return
        if not all(
            re.fullmatch(r"[A-Za-z0-9_-]{1,40}", x or "") for x in (a.person, a.session)
        ):
            p.error("Cần mã người và phiên (chữ, số, gạch ngang)")
        if (
            not a.role
            or not a.split
            or (a.split == "enroll" and a.role not in ("authorized", "revoked"))
        ):
            p.error("Kiểm tra role và split")
        folder = data_directory() / "captures" / a.session
        folder.mkdir(parents=True, exist_ok=True)
        labels = {
            k: getattr(a, k)
            for k in (
                "person",
                "session",
                "split",
                "role",
                "distance",
                "angle",
                "light",
                "config",
            )
        }
        meta = folder / "session.json"
        try:
            with meta.open("x", encoding="utf8") as out:
                json.dump(labels, out, ensure_ascii=False)
        except FileExistsError:
            if json.loads(meta.read_text(encoding="utf8")) != labels:
                p.error("Phiên đã có nhãn khác. Chọn mã phiên mới.")
        saved = errors = duplicates = 0
        started = time.perf_counter()
        for index in range(a.count):
            try:
                raw, (w, h), ms = fetch(client, url)
                digest = hashlib.sha256(raw).hexdigest()
                stamp = time.time_ns()
                name = f"{stamp}-{digest}.jpg"
                if next(folder.glob("*-" + digest + ".jpg"), None):
                    duplicates += 1
                    print("Bỏ ảnh trùng", index + 1)
                else:
                    (folder / name).write_bytes(raw)
                    with (folder / "frames.jsonl").open("a", encoding="utf8") as out:
                        out.write(
                            json.dumps(
                                dict(
                                    file=name,
                                    sha256=digest,
                                    timestamp_ns=stamp,
                                    width=w,
                                    height=h,
                                    bytes=len(raw),
                                    receive_ms=ms,
                                )
                            )
                            + "\n"
                        )
                    saved += 1
                    print(
                        index + 1, "/", a.count, name[:19], w, h, ms, "ms", flush=True
                    )
            except (ValueError, OSError, requests.RequestException) as exc:
                errors += 1
                print("Lỗi thu ảnh:", exc, flush=True)
            if index + 1 < a.count:
                time.sleep(a.interval)
        elapsed = time.perf_counter() - started
        rate = f"{saved / elapsed:.2f}" if elapsed > 0 else "chưa đo được"
        print(f"Đã lưu {saved}/{a.count}, trùng {duplicates}, lỗi {errors}, tốc độ {rate} ảnh/giây")
        if errors == a.count:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
