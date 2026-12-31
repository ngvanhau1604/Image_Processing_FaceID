"""Hardware-safety wording must not regress to stale pulse/power guidance."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(relative):
    return (ROOT / relative).read_text(encoding="utf8")


def test_flash_prompts_warn_never_usb_and_buck_together():
    for script in ("scripts/door.ps1", "scripts/run_integrated_lan.ps1"):
        assert "never USB + buck together" in read(script)


def test_acceptance_checklist_covers_power_gates():
    checklist = read("docs/HARDWARE_ACCEPTANCE.md")
    for required in (
        "F1A",
        "HW-803",
        "jumper **H**",
        "GPIO21",
        "GPIO14",
        "LM2596",
        "Không bao giờ cấp ESP32 bằng USB và buck cùng lúc",
        "vạch bạc",
        "Tiêu chí gọi là stable",
        "Đường lui (rollback)",
    ):
        assert required in checklist


def test_no_stale_two_second_pulse_or_offline_beep_guidance():
    evaluation = read("docs/SMART_DOOR_EVALUATION.md")
    assert "Xung khoảng 2 s" not in evaluation
    assert "Xung 4 s, nghỉ ≥ 6 s" in evaluation
    assert "báo ba nốt thấp" not in read("docs/DOOR_RUN.md")
