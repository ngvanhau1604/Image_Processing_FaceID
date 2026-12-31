from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_firmware_does_not_block_pulse_on_started_ack():
    source = (ROOT / "firmware/smart_door/smart_door.ino").read_text(encoding="utf-8")
    # Started is informational only. Sending it synchronously inside pulse()
    # could block capture and stopped reporting for two HTTP attempts, while
    # the backend already accepts stopped directly from pending.
    assert 'acknowledge(target,"started"' not in source
    assert 'acknowledge(activeRequest,"stopped",elapsed)' in source
