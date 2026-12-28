"""One YuNet pass per JPEG, bounded independent SFace probes on the original frame."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from threading import Lock
from time import perf_counter

import cv2
import numpy as np
from PIL import Image, UnidentifiedImageError

from ai_pipeline.detection import (
    FaceDetectionOptions,
    HybridFaceDetector,
    YUNET_FILENAME,
    YUNET_SHA256,
)
from ai_pipeline.gallery import CompiledGallery
from ai_pipeline.quality import MIN_FACE_SIZE, assess_face_quality_v2

SFACE_FILENAME = "face_recognition_sface_2021dec.onnx"
SFACE_SHA256 = "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"
PROFILE = f"yunet-{YUNET_SHA256[:12]}_sface-{SFACE_SHA256[:12]}_aligned-v1"
MAX_BYTES = 1_000_000
MAX_PROBES = 8
# Preserve group detail on wide frames without upscaling VGA or running YuNet twice.
DETECT_MAX_SIDE = 960


@dataclass(frozen=True)
class Probe:
    reason: str
    vector: bytes | None = None


@dataclass(frozen=True)
class Observation(Probe):
    # The frame-level vector is strictly single-face (enrollment and offline replay).
    boxes: tuple = ()
    probes: tuple[Probe, ...] = ()
    count: int = 0


class Vision:
    def __init__(
        self,
        directory,
        *,
        max_side=DETECT_MAX_SIDE,
        score_threshold=0.9,
        min_face=MIN_FACE_SIZE,
        preprocess="original",
        alignment="landmarks",
    ):
        self.min_face = min_face
        self.activation_px = min_face
        self.preprocess = preprocess
        self.alignment = alignment
        self.options = FaceDetectionOptions(
            backend="yunet",
            model_path=directory / YUNET_FILENAME,
            max_side=max_side,
            score_threshold=score_threshold,
        )
        self.directory = directory
        self.lock = Lock()
        self.detector = None
        self.recognizer = None

    def load(self):
        detector = HybridFaceDetector(self.options)
        path = self.directory / SFACE_FILENAME
        if (
            not detector.status()["yunet_ready"]
            or sha256(path.read_bytes()).hexdigest() != SFACE_SHA256
        ):
            raise ValueError("unverified models")
        self.recognizer = cv2.FaceRecognizerSF.create(
            str(path), "", cv2.dnn.DNN_BACKEND_OPENCV, cv2.dnn.DNN_TARGET_CPU
        )
        self.detector = detector

    def observe(self, jpeg, timings=None, *, enrolling=False):
        start = perf_counter()
        try:
            with Image.open(BytesIO(jpeg)) as header:
                if (
                    header.format != "JPEG"
                    or max(header.size) > 2048
                    or min(header.size) < 32
                ):
                    return Observation("invalid_jpeg")
            frame = cv2.imdecode(
                np.frombuffer(jpeg, dtype=np.uint8),
                cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION,
            )
            if frame is None:
                return Observation("invalid_jpeg")
        except (
            ValueError,
            OSError,
            UnidentifiedImageError,
            Image.DecompressionBombError,
            cv2.error,
        ):
            return Observation("invalid_jpeg")
        if timings is not None:
            timings["decode_ms"].append((perf_counter() - start) * 1000)
        with self.lock:
            try:
                if self.detector is None:
                    self.load()
                start = perf_counter()
                detector_frame = frame
                if self.preprocess == "clahe":
                    lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB)
                    lab[:, :, 0] = cv2.createCLAHE(2.0, (8, 8)).apply(lab[:, :, 0])
                    detector_frame = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
                faces = self.detector.landmark_rows(detector_frame)
                if timings is not None:
                    timings["detect_ms"].append((perf_counter() - start) * 1000)
                if not faces:
                    return Observation("no_face")
                # Keep detector order and the original count, even on poor quality or overflow.
                rows = faces[:MAX_PROBES]
                boxes = tuple(tuple(float(v) for v in row[:4]) for row in rows)
                if enrolling and len(faces) > 1:
                    return Observation("multiple_faces", boxes=boxes, count=len(faces))
                probes = tuple(
                    Probe("small") if not enrolling and min(row[2:4]) < self.activation_px
                    else self._probe(frame, row, timings) for row in rows
                )
                if len(faces) > 1:
                    return Observation("multiple_faces", boxes=boxes, probes=probes, count=len(faces))
                return Observation(probes[0].reason, probes[0].vector, boxes, probes, 1)
            except (ValueError, OSError, cv2.error):
                return Observation("ai_unavailable")

    def _probe(self, frame, row, timings):
        try:
            x, y, w, h = row[:4]
            crop = frame[
                max(0, int(y)) : max(0, int(np.ceil(y + h))),
                max(0, int(x)) : max(0, int(np.ceil(x + w))),
            ]
            if min(w, h) < self.min_face:
                return Probe("small")
            quality = assess_face_quality_v2(crop)
            if not quality.accepted:
                reason = (quality.reason or "").lower()
                label = next(
                    (
                        s
                        for s in ("small", "dark", "overexposed", "blurry")
                        if s in reason
                    ),
                    "low_detail",
                )
                return Probe(label)
            start = perf_counter()
            aligned = (
                self.recognizer.alignCrop(frame, row)
                if self.alignment == "landmarks"
                else cv2.resize(crop, (112, 112))
            )
            if timings is not None:
                timings["align_ms"].append((perf_counter() - start) * 1000)
            start = perf_counter()
            vector = self.recognizer.feature(aligned).ravel().astype("<f4")
            if timings is not None:
                timings["embedding_ms"].append((perf_counter() - start) * 1000)
            if (
                vector.shape != (128,)
                or not np.isfinite(vector).all()
                or np.linalg.norm(vector) < 1e-8
            ):
                return Probe("ai_unavailable")
            return Probe("face", vector.tobytes())
        except (ValueError, OSError, cv2.error):
            return Probe("ai_unavailable")


def rank_many(db, vectors):
    if not vectors:
        return []
    gallery = {}
    for row in db.execute(
        """SELECT t.person,t.vector FROM templates t JOIN people p ON t.person=p.id
                             WHERE p.consent=1 AND t.profile=?""",
        (PROFILE,),
    ):
        gallery.setdefault(row[0], []).append(np.frombuffer(row[1], dtype="<f4"))
    compiled = CompiledGallery(gallery, 128, metric="cosine")
    return compiled.match_many(
        [np.frombuffer(vector, dtype="<f4") for vector in vectors], threshold=-1, margin=0
    )
