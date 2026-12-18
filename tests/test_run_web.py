"""Check the real launcher without binding a port or reading user data."""

import sys
from contextlib import ExitStack
from unittest.mock import patch

import pytest

from scripts.run_web import main


@pytest.fixture(autouse=True)
def isolate_launcher(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.chdir(".")
    with ExitStack() as stack:
        for stream in ("stdout", "stderr"):
            stack.enter_context(patch.object(sys, stream))
        yield


@pytest.mark.parametrize("args", [
    ["--host", "0.0.0.0"], ["--cert", "server.pem"], ["--key", "server.key"],
])
def test_launcher_rejects_incomplete_tls(args, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run_web.py", *args])
    with patch("uvicorn.run") as run, pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    run.assert_not_called()


@pytest.mark.parametrize("host,cert,key", [
    ("127.0.0.1", None, None), ("0.0.0.0", "server.pem", "server.key"),
])
def test_launcher_serves_door_app(host, cert, key, monkeypatch):
    args = ["--host", host, "--cert", cert, "--key", key] if cert else []
    monkeypatch.setattr(sys, "argv", ["run_web.py", *args])
    with patch("uvicorn.run") as run:
        main()
    assert run.call_args.args == ("smartdoor.server:app",)
    options = run.call_args.kwargs
    assert (options["host"], options["port"]) == (host, 8000)
    assert (options["ssl_certfile"], options["ssl_keyfile"]) == (cert, key)
