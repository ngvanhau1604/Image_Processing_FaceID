"""Bounded roll-aware detection, bounded independent SFace probes on the original frame."""

from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
import json
import logging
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

from .roll import Detection, Search, detect, same_face

log = logging.getLogger(__name__)

SFACE_FILENAME = "face_recognition_sface_2021dec.onnx"
SFACE_SHA256 = "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"
PROFILE = f"yunet-{YUNET_SHA256[:12]}_sface-{SFACE_SHA256[:12]}_aligned-v1"
MAX_BYTES = 1_000_000
MAX_PROBES = 8
# Preserve group detail on wide frames without upscaling VGA.
DETECT_MAX_SIDE = 960


@dataclass(frozen=True)
class Probe:
    reason: str
    vector: bytes | None = None
    diagnostics: dict | None = field(default=None, kw_only=True)


@dataclass(frozen=True)
class Observation(Probe):
    # The frame-level vector is strictly single-face (enrollment and offline replay).
    boxes: tuple = ()
    probes: tuple[Probe, ...] = ()
    count: int = 0
    scale_vector: bytes | None = None
    liveness: object | None = None  # smartdoor.liveness.LivenessResult when checked
    pose: dict | None = None
    scale_diagnostics: dict | None = None


def pose_from_row(row):
    """Relative pose proxies from YuNet landmarks; no image retained."""
    try:
        m=np.asarray(row[4:14],dtype=float).reshape(5,2)
        eye=m[1]-m[0]
        dist=max(float(np.linalg.norm(eye)),1.0)
        from math import atan2,degrees
        roll=degrees(atan2(eye[1],eye[0]))
        yaw=float((m[2,0]-(m[0,0]+m[1,0])/2)/dist)
        pitch=float((m[2,1]-(m[0,1]+m[1,1])/2)/dist)
        return {"roll":roll,"yaw":yaw,"pitch":pitch,"side":float(min(row[2:4])),"score":float(row[14]) if len(row)>14 else 0}
    except Exception:
        return None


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
        liveness=None,
    ):
        self.min_face = min_face
        self.activation_px = min_face
        self.preprocess = preprocess
        self.alignment = alignment
        self.liveness = liveness
        self.options = FaceDetectionOptions(
            backend="yunet",
            model_path=directory / YUNET_FILENAME,
            max_side=max_side,
            score_threshold=score_threshold,
        )
        self.directory = directory
        self.lock = Lock()
        self.searches = {}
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

    def observe(self, jpeg, timings=None, *, enrolling=False, stream=None, thorough=False):
        if not jpeg.endswith(b"\xff\xd9"):
            return Observation("invalid_jpeg")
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
                search = self.searches.setdefault(stream, Search()) if stream is not None else None
                faces, passes = detect(self.detector, detector_frame, enrolling, search, thorough)
                if log.isEnabledFor(logging.DEBUG):
                    log.debug("detect_ms=%.1f passes=%d count=%d corrections=%s",
                              (perf_counter()-start)*1000, passes, len(faces),
                              [face.angle for face in faces[:MAX_PROBES]])
                if timings is not None:
                    timings["passes"].append(passes)
                    timings["detect_ms"].append((perf_counter() - start) * 1000)
                image_diag = {"image_width": int(frame.shape[1]),
                              "image_height": int(frame.shape[0]),
                              "jpeg_bytes": len(jpeg)}
                if not faces:
                    return Observation("no_face", diagnostics=image_diag)
                # Keep detector order and the original count, even on poor quality or overflow.
                rows = faces[:MAX_PROBES]
                boxes = tuple(tuple(float(v) for v in face.row[:4]) for face in rows)
                if enrolling and len(faces) > 1:
                    return Observation("multiple_faces", boxes=boxes, count=len(faces),
                                       diagnostics=image_diag)
                probes = tuple(
                    Probe("small", diagnostics=self._face_diag(frame, face.row))
                    if face.side < (self.min_face if enrolling else self.activation_px)
                    else self._probe(frame, face.row, timings, face.corners) for face in rows
                )
                if len(faces) > 1:
                    return Observation("multiple_faces", boxes=boxes, probes=probes,
                                       count=len(faces), diagnostics=image_diag)
                native = probes[0]
                live = None
                if self.liveness is not None and not enrolling and native.vector is not None:
                    start = perf_counter()
                    live = self.liveness.evaluate(frame, rows[0].row[:4])
                    if timings is not None:
                        timings["liveness_ms"].append((perf_counter() - start) * 1000)
                extra = None
                extra_diag = None
                if (stream == "door-kit" and not enrolling and native.vector is not None
                        and rows[0].angle == 0 and rows[0].side >= 150 and self.alignment == "landmarks"):
                    near = self._near_probe(frame, rows[0], timings)
                    if near is not None:
                        extra, extra_diag = near.vector, near.diagnostics
                diag = dict(image_diag)
                diag.update(native.diagnostics or {})
                return Observation(native.reason, native.vector, boxes, probes, 1, extra, live,
                                   pose_from_row(rows[0].row), diagnostics=diag, scale_diagnostics=extra_diag)
            except (ValueError, OSError, cv2.error):
                return Observation("ai_unavailable")

    def _near_probe(self, frame, face, timings):
        """Re-estimate landmarks at the scale of typical enrollment faces."""
        try:
            ratio = 110 / face.side
            small = cv2.resize(frame, None, fx=ratio, fy=ratio, interpolation=cv2.INTER_AREA)
            rows = self.detector.landmark_rows(small)
            if len(rows) != 1:
                return None
            row = np.asarray(rows[0], dtype=np.float32)
            mapped = row.copy()
            mapped[:14] /= ratio
            if not same_face(face, Detection(mapped, min(mapped[2:4]))):
                return None
            shift = np.linalg.norm((mapped[4:14] - face.row[4:14]).reshape(5, 2), axis=1).max()
            log.debug("near landmark_shift=%.3f", shift / face.side)
            if shift > 0.12 * face.side:
                return None
            return self._probe(small, row, timings)
        except (ValueError, OSError, cv2.error):
            return None

    @staticmethod
    def _face_diag(frame, row, quality=None):
        """Non-image diagnostics: geometry, pose and measured quality only."""
        x, y, w, h = (float(v) for v in row[:4])
        pose = pose_from_row(row) or {}
        diag = {
            "face_width": round(w, 1), "face_height": round(h, 1),
            "face_side": round(min(w, h), 1),
            "face_ratio": round(min(w, h) / max(1, min(frame.shape[:2])), 4),
            "center_x": round((x + w / 2) / max(1, frame.shape[1]), 4),
            "center_y": round((y + h / 2) / max(1, frame.shape[0]), 4),
            "detector_score": round(float(pose.get("score") or 0), 4),
            "roll": round(float(pose.get("roll") or 0), 3),
            "yaw": round(float(pose.get("yaw") or 0), 4),
            "pitch": round(float(pose.get("pitch") or 0), 4),
        }
        if quality is not None:
            diag["quality_score"] = quality.score
            diag["quality_reason"] = quality.reason
            if quality.metrics is not None:
                diag["quality"] = {
                    key: round(float(getattr(quality.metrics, key)), 4)
                    for key in ("brightness", "contrast", "laplacian_variance",
                                "tenengrad", "shadow_fraction", "highlight_fraction",
                                "noise_sigma", "impulse_fraction")
                }
        return diag

    def _probe(self, frame, row, timings, corners=None):
        try:
            x, y, w, h = row[:4]
            crop = frame[
                max(0, int(y)) : max(0, int(np.ceil(y + h))),
                max(0, int(x)) : max(0, int(np.ceil(x + w))),
            ]
            if min(w, h) < self.min_face:
                return Probe("small", diagnostics=self._face_diag(frame, row))
            marks = row[4:14].reshape(5, 2)
            if not np.isfinite(marks).all() or np.any(marks < 0) or np.any(marks >= frame.shape[1::-1]):
                return Probe("edge", diagnostics=self._face_diag(frame, row))
            mask = None
            if corners is not None:
                mask = np.zeros(crop.shape[:2], np.uint8)
                offset = [max(0, int(x)), max(0, int(y))]
                cv2.fillConvexPoly(mask, np.rint(corners - offset).astype(np.int32), 1)
            quality = assess_face_quality_v2(crop, mask)
            log.debug("size=%.0fx%.0f quality=%s metrics=%s", w, h, quality.reason, quality.metrics)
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
                return Probe(label, diagnostics=self._face_diag(frame, row, quality))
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
                return Probe("ai_unavailable", diagnostics=self._face_diag(frame, row, quality))
            return Probe("face", vector.tobytes(), diagnostics=self._face_diag(frame, row, quality))
        except (ValueError, OSError, cv2.error):
            return Probe("ai_unavailable")


def calibration_state(device, version):
    if device["profile"] != PROFILE or device["threshold"] is None or device["margin"] is None:
        return "missing"
    try:
        metadata = json.loads(device["calibration"] or "{}")
    except (TypeError, ValueError):
        return "stale"
    if not isinstance(metadata, dict):
        return "stale"
    if "gallery_revision" not in metadata:
        return "legacy" if version == 0 else "stale"
    return "current" if metadata["gallery_revision"] == version else "stale"


def revision(db):
    return db.execute("SELECT revision FROM gallery_state WHERE id=1").fetchone()[0]


def compiled_gallery(db, cache=None):
    key = (PROFILE, revision(db))
    if cache is not None and key in cache:
        return cache[key]
    return build_gallery(db, cache, key)


# Every active enrollment session scores at full weight. Active sessions
# often hold alternating appearance states (glasses / no glasses); a recency
# penalty made whichever state was enrolled earlier fall below threshold
# (measured 02/01/2027: cross-state similarity ~0.63 vs ~0.73-0.76 within a
# state, so the older state could not afford a further 2% cut). Aging is
# handled by archiving excess sessions, never by discounting an active one.
SESSION_WEIGHTS = (1.00, 1.00, 1.00)


def session_weights(db):
    """Map active session id -> score weight (always 1.00; see SESSION_WEIGHTS)."""
    weights, rank = {}, {}
    for sid, person in db.execute(
        """SELECT id,person FROM enrollment_sessions WHERE active=1
           ORDER BY person,created_at DESC,id DESC"""
    ):
        index = rank.get(person, 0)
        rank[person] = index + 1
        weights[sid] = SESSION_WEIGHTS[min(index, len(SESSION_WEIGHTS) - 1)]
    return weights


def build_gallery(db, cache, key):
    gallery = {}
    weights = session_weights(db)
    for row in db.execute(
        """SELECT t.person,t.vector,t.session FROM templates t JOIN people p ON t.person=p.id
           LEFT JOIN enrollment_sessions s ON s.id=t.session
           WHERE p.consent=1 AND t.profile=? AND (t.session IS NULL OR s.active=1)""",
        (PROFILE,),
    ):
        gallery.setdefault(row[0], []).append(
            (np.frombuffer(row[1], dtype="<f4"), weights.get(row[2], 1.00)))
    compiled = CompiledGallery(gallery, 128, metric="cosine")
    if cache is not None:
        cache.clear()
        cache[key] = compiled
    return compiled


def rank_many(db, vectors, cache=None):
    if not vectors:
        return []
    return compiled_gallery(db, cache).match_many(
        [np.frombuffer(vector, dtype="<f4") for vector in vectors], threshold=-1, margin=0
    )


def session_scores(db, person, vector):
    """Best raw cosine per active session of one person, for diagnostics.

    Alternating appearance states (glasses / no glasses) form separate
    clusters; the door log must show which session won and how the other
    state scored, instead of one blended number. Raw scores: active
    sessions all carry weight 1.00, so these equal the gallery scores.
    """
    if person is None or vector is None:
        return []
    probe = np.frombuffer(vector, dtype="<f4").astype(np.float64)
    norm = np.linalg.norm(probe)
    if probe.shape != (128,) or not np.isfinite(probe).all() or norm < 1e-8:
        return []
    probe = probe / norm
    best = {}
    for sid, label, blob in db.execute(
        """SELECT t.session,s.label,t.vector FROM templates t
           LEFT JOIN enrollment_sessions s ON s.id=t.session
           WHERE t.person=? AND t.profile=? AND (t.session IS NULL OR s.active=1)""",
        (person, PROFILE),
    ):
        item = np.frombuffer(blob, dtype="<f4").astype(np.float64)
        size = np.linalg.norm(item)
        if item.shape != (128,) or not np.isfinite(item).all() or size < 1e-8:
            continue
        score = float(probe @ item / size)
        key = sid
        if key not in best or score > best[key]["score"]:
            best[key] = {"session": sid, "label": label or "thuong",
                         "score": round(score, 4)}
    return sorted(best.values(), key=lambda row: -row["score"])
