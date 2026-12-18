def pytest_addoption(parser):
    parser.addoption("--run-door-browser", action="store_true", default=False, help="Run Smart Door IoT Chromium + real ONNX demo")
