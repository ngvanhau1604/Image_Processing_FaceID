import pathlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "smartdoor/web/app.js").read_text(encoding="utf-8")
INDEX = (ROOT / "smartdoor/web/index.html").read_text(encoding="utf-8")
ACCESS = (ROOT / "smartdoor/access.py").read_text(encoding="utf-8")


def test_live_panel_has_dedicated_liveness_line():
    assert 'id="liveLiveness"' in INDEX
    assert 'livenessText(result.liveness_status, result.liveness_score, result.liveness_mode)' in APP
    # Cache-busting versions must exist and agree between CSS and JS;
    # pinning one literal version breaks on every legitimate bump.
    versions = re.findall(r"(?:style\.css|app\.js)\?v=([0-9A-Za-z-]+)", INDEX)
    assert len(versions) == 2 and versions[0] == versions[1]


def test_history_face_cell_shows_liveness():
    assert "livenessText(e.liveness_status, e.liveness_score, e.liveness_mode)" in APP
    assert "lines.push(live)" in APP


def test_preview_summary_carries_liveness_mode():
    assert "liveness_mode=getattr(getattr(state" in ACCESS


def test_simple_and_full_views_and_plain_history():
    assert 'id="viewToggle"' in INDEX
    assert 'data-category="failed"' in INDEX and 'data-category="success"' in INDEX
    assert 'id="opensSummary"' in INDEX
    assert "turnText" in APP and "Chi tiết kỹ thuật" in APP
    assert "body.simple" in pathlib.Path("smartdoor/web/style.css").read_text(encoding="utf-8")

def test_simple_view_hides_device_management_and_shows_status_dot():
    assert 'id="doorStatus"' in INDEX
    css = pathlib.Path("smartdoor/web/style.css").read_text(encoding="utf-8")
    assert "body.simple .bar" in css and "min-height:48px" in css
    assert "setDoorStatus" in APP and "Camera đang hoạt động" in APP

def test_simple_history_opens_are_cards_not_confusing_line():
    assert 'id="opensCards"' in INDEX and "opensCards" in APP
    css = pathlib.Path("smartdoor/web/style.css").read_text(encoding="utf-8")
    assert "body.simple #opensSummary{display:none}" in css

def test_history_excludes_no_face_and_has_empty_state():
    access = pathlib.Path("smartdoor/access.py").read_text(encoding="utf-8")
    assert access.count("no_face','duplicate_frame") >= 2
    assert "Chưa có lượt nào trong mục này" in APP

def test_simple_view_shows_decisions_not_technical_counts():
    css = pathlib.Path("smartdoor/web/style.css").read_text(encoding="utf-8")
    for hidden in ["#codeLabel", "#thConsent", "#enrollHelp", "#sessionTitle", "#historyHelp", "#thDecision"]:
        assert hidden in css
    assert '"Đủ"' in APP and '"Cần bổ sung"' in APP and '"Chưa có"' in APP
    assert '"Cho vào"' in APP and '"Không cho vào"' in APP
    assert "Chờ người đến cửa" in APP and "Đã thêm khuôn mặt xong. Dùng được ngay." in APP


def test_web_runtime_login_simple_demo_history():
    """Execute app.js (not just node --check): load, login, toggle, history.

    Regression: applyView() ran at load and assigned peopleSignature before
    its let declaration (TDZ), killing the script so login never attached.
    """
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node not available")
    result = subprocess.run([node, str(ROOT / "tests/web_runtime_harness.mjs"), str(ROOT)],
                            capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "HARNESS PASS" in result.stdout


def test_manual_unlock_warns_it_bypasses_liveness():
    assert 'id="manualLivenessNote"' in INDEX
    assert "bỏ qua kiểm tra người thật (liveness)" in INDEX
    assert "BỎ QUA kiểm tra người thật (liveness)" in APP
    assert "ĐANG CHẶN ảnh giả" in APP
