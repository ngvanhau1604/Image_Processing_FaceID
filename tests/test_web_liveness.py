import pathlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "smartdoor/web/app.js").read_text(encoding="utf-8")
INDEX = (ROOT / "smartdoor/web/index.html").read_text(encoding="utf-8")
ACCESS = (ROOT / "smartdoor/access.py").read_text(encoding="utf-8")


def test_live_panel_has_dedicated_liveness_line():
    assert 'id="liveLiveness"' in INDEX
    assert 'livenessText(result.liveness_status, result.liveness_score, result.liveness_mode)' in APP
    assert "app.js?v=session-weights-auto-calibration-1" in INDEX  # bust cached pre-liveness script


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
    assert "body.simple" in pathlib.Path("smartdoor/web/style.css").read_text()
