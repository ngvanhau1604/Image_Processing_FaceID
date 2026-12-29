from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "smartdoor/web/app.js").read_text(encoding="utf-8")
INDEX = (ROOT / "smartdoor/web/index.html").read_text(encoding="utf-8")
ACCESS = (ROOT / "smartdoor/access.py").read_text(encoding="utf-8")


def test_live_panel_has_dedicated_liveness_line():
    assert 'id="liveLiveness"' in INDEX
    assert 'livenessText(result.liveness_status, result.liveness_score, result.liveness_mode)' in APP
    assert "app.js?v=enroll-sessions-1" in INDEX  # bust cached pre-liveness script


def test_history_face_cell_shows_liveness():
    assert "livenessText(e.liveness_status, e.liveness_score, e.liveness_mode)" in APP
    assert "lines.push(live)" in APP


def test_preview_summary_carries_liveness_mode():
    assert "liveness_mode=getattr(getattr(state" in ACCESS
