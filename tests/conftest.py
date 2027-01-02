import os

# Most fixtures fake Vision without liveness results; they exercise other
# behaviour, so the suite opts out explicitly. Production default is
# enforce (see smartdoor.liveness.DEFAULT_MODE); liveness tests set the
# mode on the app explicitly.
os.environ.setdefault("SMARTDOOR_LIVENESS_MODE", "observe")

def pytest_addoption(parser):
    parser.addoption("--run-door-browser", action="store_true", default=False, help="Run Smart Door IoT Chromium + real ONNX demo")
