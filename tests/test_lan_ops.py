"""No system settings, physical board or real credentials involved."""
from ipaddress import ip_network
import shutil
import socket
import subprocess
from types import SimpleNamespace

import pytest

from smartdoor import lan_ops as ops
from smartdoor.hardware import make_tls, PIN_NAMES, prepare_firmware
from smartdoor.setup import provision
from smartdoor.storage import ROOT, Store


def fixture(root, address="127.0.0.1"):
    store = Store(root)
    provision(store, "fixture", "disposable-fixture")
    make_tls(root, address)
    profile = dict(
        sensor="OV3660", pinout_source="test",
        camera=dict(zip(PIN_NAMES, [11, 9, 8, 10, 12, 18, 17, 16, 15, 13, 6, 7, 4, 5, -1, -1])),
        relay=dict(gpio=21, active_high=True),
        buzzer=dict(gpio=14, verified_pwm_driver=True, source="test"),
    )
    prepare_firmware(store, profile, f"https://{address}:8443", "fixture", "fixture", address, True, True)
    store.engine.dispose()


def test_clock_start_query_and_release():
    with ops.clock("127.0.0.1", ip_network("127.0.0.0/8"), 0) as port:
        assert ops.probe_clock("127.0.0.1", port)
        with pytest.raises(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
            other.bind(("127.0.0.1", port))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
        other.bind(("127.0.0.1", port))


def test_private_network_rotation_and_https(tmp_path, monkeypatch):
    fixture(tmp_path, "192.168.1.100")
    monkeypatch.setenv("SMARTDOOR_HOME", str(tmp_path))
    header = ops.header_path(tmp_path)
    old = header.read_bytes()
    database = (tmp_path/"smartdoor.db").read_bytes()
    with pytest.raises(ValueError):
        ops.configured(tmp_path, "127.0.0.1")
    backup = ops.rotate_network(tmp_path, "127.0.0.1")
    assert old == (backup/header.name).read_bytes()
    assert database == (tmp_path/"smartdoor.db").read_bytes()
    for line in old.splitlines():
        if not any(x in line for x in (b"BASE_URL", b"TRUST_CA", b"NTP_HOST")):
            assert line in header.read_bytes()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with ops.backend(tmp_path, "127.0.0.1", port):
        assert ops.probe_web(tmp_path, "127.0.0.1", port)
        assert not ops.probe_web(backup, "127.0.0.1", port)
    assert not ops.probe_web(tmp_path, "127.0.0.1", port)


def test_network_failure_rolls_back(tmp_path, monkeypatch):
    fixture(tmp_path)
    paths = [ops.header_path(tmp_path), *(tmp_path/"tls").iterdir()]
    before = [p.read_bytes() for p in paths]
    replace = ops.os.replace

    def fail(src, dst):
        if dst == ops.header_path(tmp_path):
            raise PermissionError()
        replace(src, dst)

    monkeypatch.setattr(ops.os, "replace", fail)
    with pytest.raises(PermissionError):
        ops.rotate_network(tmp_path, "192.168.2.3")
    assert before == [p.read_bytes() for p in paths]


@pytest.mark.parametrize("scenario", ["closed", "stop", "busy", "firewall"])
def test_session_lifecycle_without_windows_mutations(tmp_path, monkeypatch, scenario):
    calls = []
    token = "a"*32
    monkeypatch.setattr(ops, "configured", lambda *_: None)
    monkeypatch.setattr(ops, "probe_web", lambda *_: True)
    monkeypatch.setattr(ops, "probe_clock", lambda *_: scenario != "busy")
    monkeypatch.setattr(ops, "backend", lambda *_: pytest.fail("duplicate backend"))

    def rules(mode, *_):
        calls.append(mode)
        if scenario == "firewall" and mode != "Restore":
            raise OSError("unavailable")

    def busy(*_):
        raise OSError("busy")

    monkeypatch.setattr(ops, "windows_rules", rules)
    monkeypatch.setattr(ops, "clock", busy)
    if scenario == "stop":
        (tmp_path/(token+".stop")).touch()
    owner = SimpleNamespace(is_running=lambda: scenario == "stop")
    args = tmp_path, "127.0.0.1", None, owner, token
    if scenario in ("busy", "firewall"):
        with pytest.raises(OSError):
            ops.run(*args)
    else:
        ops.run(*args)
    assert calls == ["Start" if scenario == "busy" else "Reuse", "Restore"]
    assert not (tmp_path/(token+".ready")).exists()


@pytest.mark.skipif(not shutil.which("powershell.exe"), reason="Windows PowerShell")
def test_windows_scripts_parse_and_undo_only_owned_rules(tmp_path):
    code = r'''
    $ErrorActionPreference="Stop"
    Get-ChildItem scripts\*.ps1 | ForEach-Object {
        $errors=$null
        [System.Management.Automation.Language.Parser]::ParseFile($_.FullName,[ref]$null,[ref]$errors) | Out-Null
        if ($errors) { throw $errors }
    }
    $global:removed=@()
    $global:services=@()
    function Get-NetFirewallRule($Name,$ErrorAction) { $Name }
    function Remove-NetFirewallRule { process { $global:removed += $_ } }
    function Start-Service($Name) { $global:services += $Name }
    $token="a"*32
    $folder=$env:TEST_DOOR_FOLDER
    New-Item -ItemType File -Path (Join-Path $folder "$token.w32") | Out-Null
    & .\scripts\lan_rules.ps1 Restore $folder 127.0.0.1 $token
    if (($removed -join ",") -ne "SmartDoor-$token-UDP,SmartDoor-$token-TCP") { throw "Rule mismatch" }
    if (($services -join ",") -ne "W32Time") { throw "Clock mismatch" }
    if (Test-Path (Join-Path $folder "$token.w32")) { throw "Marker still exists" }
    '''
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", code],
                   check=True, cwd=ROOT, env={**ops.os.environ, "TEST_DOOR_FOLDER": str(tmp_path)})


def test_diagnostics_skip_reboots_and_count_serial(tmp_path):
    report = ops.metrics([(100, 70, "no_face", "a"), (5000, 4970, "processing_timeout", "a"),
                          (50000, None, "no_face", "b")])
    assert report["gap_ms_p50_p95"] == [4900, 4900] and report["gaps_over_3500"] == 1
    assert report["processing_timeout"] == 1
    path = tmp_path/"serial.log"
    path.write_text("status=-3 other\nstatus=200\naudio_start=tick1\npulse_ms=3990\n", encoding="utf-8")
    assert ops.serial_summary(path) == {"status=-3": 1, "status=200": 1, "audio_start=tick1": 1, "pulse_ms=3990": 1}


def test_link_report_matches_attempts_without_exposing_request_ids(tmp_path):
    from datetime import datetime
    from smartdoor.link_report import report

    key, fail = "a"*32, "b"*32
    stamp = "2026-12-29T13:09:37.6000000+07:00"
    end = int(datetime.fromisoformat(stamp).timestamp()*1000)
    (tmp_path/"serial.log").write_text(
        f"2026-12-29T12:09:00+07:00 request={fail} path=/api/v1/access/verify status=-3\n"
        f"{stamp} request={fail} capture_ms=20\n"
        f"{stamp} request={fail} path=/api/v1/access/verify status=-3 tx_ms=2200 reused=1\n"
        f"{stamp} request={key} capture_ms=30 idle_ms=40 planned_ms=40\n"
        f"{stamp} request={key} path=/api/v1/access/verify status=200 tx_ms=350 reused=0\n"
        f"{stamp} audio_start=offline\n", encoding="utf-8"
    )
    (tmp_path/"lan.log").write_text(
        "DEBUG:smartdoor.access:verify " + str(dict(request=key, body_ms=500, ai_ms=32)) +
        " send_ms=0.1 total_ms=536.0\n", encoding="utf-8")
    result = report(tmp_path, [(end-4308, "boot", "c"*32), (end, "boot", key)], end)
    assert result["window"]["status=-3"] == result["window"]["audio_offline"] == 1
    assert result["window"]["new_tls_attempts"] == 1
    assert result["esp_p50_p95"]["tx_ms"] == [350, 2200]
    assert result["p95_gap_final_request"]["gap_ms"] == 4308
    assert result["p95_gap_final_request"]["body_ms"] == 500
    assert result["p95_gap_final_request"]["tx_ms"] == 350
    assert result["p95_gap_final_request"]["send_ms"] == .1
    assert key not in str(result)
    assert report(tmp_path, [], end+901000)["window"]["serial_attempts"] == 0


def test_rotate_logs_only_oversized(tmp_path):
    (tmp_path / "lan.log").write_bytes(b"x" * 100)
    (tmp_path / "lan.log.1").write_bytes(b"old1")
    (tmp_path / "serial.log").write_bytes(b"small")
    ops.rotate_logs(tmp_path, limit=50)
    assert not (tmp_path / "lan.log").exists()
    assert (tmp_path / "lan.log.1").read_bytes() == b"x" * 100
    assert (tmp_path / "lan.log.2").read_bytes() == b"old1"
    assert (tmp_path / "serial.log").read_bytes() == b"small"
