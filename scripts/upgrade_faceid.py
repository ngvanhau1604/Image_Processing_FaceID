"""Install the demo detectors and migrate only known legacy defaults in .env."""

from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def migrate_defaults(path):
    if not path.exists():
        return []
    old = path.read_bytes()
    new = old
    changes = []
    for key, previous, value in (("FACE_DETECTION_BACKEND", "hog", "yunet"),
                                 ("FACE_DISTANCE_THRESHOLD", "0.52", "0.48"),
                                 ("FACE_DISTANCE_MARGIN", "0.04", "0.06")):
        pattern = rb"(?m)^([ \t]*" + key.encode() + rb"[ \t]*=[ \t]*)" + re.escape(previous.encode()) + rb"(?=[ \t]*(?:#|\r?$))"
        new, count = re.subn(pattern, lambda match: match[1] + value.encode(), new)
        if count:
            changes.append(key)
    if changes:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(new)
        try:
            if old != path.read_bytes():
                raise RuntimeError(".env changed during setup. Rerun after saving your edits.")
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return changes


def main():
    os.chdir(ROOT)
    if sys.prefix == sys.base_prefix:
        raise SystemExit("Use the AttendAI virtual environment.")
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "onnxruntime>=1.20,<2"], check=True)

    from ai_pipeline.detection import FaceDetectionOptions, HybridFaceDetector
    from ai_pipeline.minifasnet import load_minifasnet_detector
    from backend.app.config import Settings
    from scripts.download_face_detector import download_detector
    from scripts.download_liveness_models import download_models

    settings = Settings()
    download_detector(settings.face_detection_model_path.parent)
    download_models(settings.pad_model_dir)
    yunet = HybridFaceDetector(FaceDetectionOptions(backend="yunet", model_path=settings.face_detection_model_path))
    if not yunet.status()["yunet_ready"] or not load_minifasnet_detector(settings.pad_model_dir).ready:
        raise SystemExit("Model check failed. Verify model paths and ONNX Runtime.")
    changes = migrate_defaults(ROOT / ".env")
    print("YuNet + MiniFASNet ready. Updated defaults:", ", ".join(changes) or "none")
    print("Restart the web server to use the new settings.")


if __name__ == "__main__":
    main()
