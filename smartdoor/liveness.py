"""Passive MiniFASNet liveness (PAD) for Smart Door, enforcing by default.

Adapted from the AttendAI branch (ai_pipeline/minifasnet.py): two crop scales
(2.7 and 4.0), 80x80 BGR 0..255 input, live class index 1, both networks must
agree. Field measurement on 2027-01-02 separated real people (about
0.97-1.00) from a photo grant (about 0), so the door ships in "enforce"
mode: spoof/uncertain/unavailable frames never unlock. "observe"/"off" are
explicit admin opt-outs only. If the models are missing or inference fails
the status is reported as "unavailable" everywhere; it is never silently
treated as checked, and in enforce mode it fails closed.
"""

from dataclasses import dataclass
from hashlib import sha256
import logging
import os
from pathlib import Path
from threading import Lock

import cv2
import numpy as np

log = logging.getLogger(__name__)

MODEL_SPECS = (
    ("MiniFASNetV2.onnx", 2.7, "b32929adc2d9c34b9486f8c4c7bc97c1b69bc0ea9befefc380e4faae4e463907"),
    ("MiniFASNetV1SE.onnx", 4.0, "ebab7f90c7833fbccd46d3a555410e78d969db5438e169b6524be444862b3676"),
)
MODEL_VERSION = "minifasnet-v2-v1se-onnx-v1"
RELEASE_URL = "https://github.com/yakhyo/face-anti-spoofing/releases/download/weights/"
MODES = ("observe", "enforce", "off")
DEFAULT_MODE = "enforce"
DEFAULT_THRESHOLD = 0.9


@dataclass(frozen=True)
class LivenessResult:
    status: str  # live | spoof | uncertain | unavailable | not_checked
    score: float | None = None
    scores: tuple = ()
    reason: str | None = None
    model_version: str = MODEL_VERSION


def mode_from_env(env=None):
    env = os.environ if env is None else env
    mode = (env.get("SMARTDOOR_LIVENESS_MODE") or DEFAULT_MODE).strip().lower()
    if mode not in MODES:
        log.warning("liveness: unknown SMARTDOOR_LIVENESS_MODE=%r, using enforce (fail closed)", mode)
        return DEFAULT_MODE
    return mode


def threshold_from_env(env=None):
    env = os.environ if env is None else env
    try:
        value = float(env.get("SMARTDOOR_LIVENESS_THRESHOLD") or DEFAULT_THRESHOLD)
    except ValueError:
        return DEFAULT_THRESHOLD
    return value if 0.5 < value < 1 else DEFAULT_THRESHOLD


def minifasnet_tensor(frame, box, scale):
    """Context crop shifted inside the frame instead of clipping the border."""
    if frame is None or frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8:
        raise ValueError("Invalid PAD frame")
    x, y, width, height = (float(v) for v in box)
    h, w = frame.shape[:2]
    # Detector boxes may touch or slightly cross the border; clip, then crop.
    x, y = max(x, 0.0), max(y, 0.0)
    width, height = min(width, w - x), min(height, h - y)
    if not np.isfinite([x, y, width, height, scale]).all() or min(width, height) <= 0 or scale < 1:
        raise ValueError("Invalid PAD crop")
    factor = min((h - 1) / height, (w - 1) / width, scale)
    crop_w, crop_h = width * factor, height * factor
    left = min(max(x + width / 2 - crop_w / 2, 0), w - 1 - crop_w)
    top = min(max(y + height / 2 - crop_h / 2, 0), h - 1 - crop_h)
    crop = frame[int(top):int(top + crop_h) + 1, int(left):int(left + crop_w) + 1]
    resized = cv2.resize(crop, (80, 80), interpolation=cv2.INTER_LINEAR)
    return np.ascontiguousarray(resized.transpose(2, 0, 1)[None], dtype=np.float32)


class Liveness:
    """Lazy, fail-explicit PAD checker. One instance per backend process."""

    def __init__(self, directory, *, mode=None, threshold=None):
        self.directory = Path(directory)
        self.mode = mode if mode in MODES else mode_from_env()
        self.threshold = threshold if threshold is not None else threshold_from_env()
        self._sessions = None
        self._lock = Lock()
        self.error = None if self.mode == "off" else "not loaded yet"

    @property
    def ready(self):
        return bool(self._sessions)

    def status(self):
        return dict(mode=self.mode, ready=self.ready, threshold=self.threshold,
                    model_version=MODEL_VERSION, error=self.error)

    def _load(self):
        if self._sessions is not None:
            return
        sessions = []
        try:
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            for filename, scale, checksum in MODEL_SPECS:
                data = (self.directory / filename).read_bytes()
                if sha256(data).hexdigest() != checksum:
                    raise ValueError(f"checksum mismatch: {filename}")
                session = ort.InferenceSession(
                    data, sess_options=options, providers=["CPUExecutionProvider"])
                inputs, outputs = session.get_inputs(), session.get_outputs()
                if len(inputs) != 1 or inputs[0].shape[1:] != [3, 80, 80]:
                    raise ValueError("unsupported MiniFASNet input")
                if len(outputs) != 1 or outputs[0].shape[-1] != 3:
                    raise ValueError("unsupported MiniFASNet output")
                sessions.append((session, inputs[0].name, outputs[0].name, scale))
            self.error = None
        except Exception as exc:  # ImportError/OSError/onnxruntime errors: report, never hide.
            sessions = []
            self.error = f"{type(exc).__name__}: {exc}"[:200]
            log.warning("liveness unavailable (mode=%s): %s", self.mode, self.error)
        self._sessions = sessions

    def evaluate(self, frame, box):
        if self.mode == "off":
            return LivenessResult("not_checked", reason="liveness mode off")
        with self._lock:
            self._load()
            if not self._sessions:
                return LivenessResult("unavailable", reason=self.error)
            try:
                scores = []
                for session, input_name, output_name, scale in self._sessions:
                    tensor = minifasnet_tensor(frame, box, scale)
                    output = session.run([output_name], {input_name: tensor})[0]
                    logits = np.asarray(output, dtype=np.float64)
                    if logits.shape != (1, 3) or not np.isfinite(logits).all():
                        raise ValueError("invalid MiniFASNet output")
                    probability = np.exp(logits[0] - logits[0].max())
                    probability /= probability.sum()
                    scores.append(float(probability[1]))
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}"[:200]
                log.warning("liveness inference failed: %s", self.error)
                return LivenessResult("unavailable", reason=self.error)
        # Both networks must agree; never average away a low score.
        score = min(scores)
        status = "live" if score >= self.threshold else "spoof" if max(scores) <= 0.05 else "uncertain"
        return LivenessResult(status, score=score, scores=tuple(scores))
