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


def test_pause_controls_are_prominent_on_door_page():
    from pathlib import Path

    html = Path("smartdoor/web/index.html").read_text(encoding="utf-8")
    css = Path("smartdoor/web/style.css").read_text(encoding="utf-8")
    assert html.index('id="pauseCard"') < html.index('id="visit"') < html.index('class="live"')
    assert '<h2>Tạm tắt cửa</h2>' in html
    assert 'class="btn-warning" id="pauseUnlock"' in html
    assert 'class="btn-danger" id="pauseRecognition"' in html
    assert 'class="btn-primary" id="resumePauseCard"' in html
    assert 'id="pauseBanner"' in html and 'id="resumePause"' in html
    assert "style.css?v=20270101-11" in html and "app.js?v=20270101-11" in html
    assert "#pauseBanner[hidden],#pauseForm[hidden]{display:none!important}" in css


def test_no_native_confirm_dialogs_on_buttons():
    from pathlib import Path

    js = Path("smartdoor/web/app.js").read_text(encoding="utf-8")
    # Native confirm() is invisible in some embedded/automation views and
    # made danger buttons (delete person, activate pending) look dead.
    assert "if (!confirm(" not in js and "if(!confirm(" not in js
    assert "delete-person:" in js and "Bấm lại để xóa hẳn" in js
    assert "Đang xử lý thao tác trước" in js  # busy clicks give feedback


def test_browser_enrollment_is_automatic_in_ui():
    from pathlib import Path

    js = Path("smartdoor/web/app.js").read_text(encoding="utf-8")
    html = Path("smartdoor/web/index.html").read_text(encoding="utf-8")
    assert "Đang tự kiểm tra bằng camera thu mẫu" in js
    assert "Đã áp dụng và cấp quyền vào" in js
    assert "Bắt buộc lấy mẫu bằng camera ESP32" in js
    assert "không cần ra cửa" in js
    # No separate test/activate step in the normal flow.
    assert "Thử tại cửa" not in js
    assert "Kích hoạt mẫu web" not in js
    assert "tự kiểm tra bằng chính camera đó" in html
    # Deleting a person keeps door history, and the UI says so.
    assert "Lịch sử mở cửa vẫn được giữ" in js
