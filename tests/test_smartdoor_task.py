"""Static guards for the SmartDoorRun lifecycle installer/preflight.

The script only runs on the Windows demo laptop, so CI cannot execute it
against a real Task Scheduler. These tests pin the settings that fix the
observed defaults (no trigger, RestartCount 0, PT72H limit, battery stop)
and the safety boundary: read-only preflight, no power/IP/Wi-Fi changes,
no firmware or Network rotation, no secret material printed.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "scripts/smartdoor_task.ps1").read_text(encoding="utf8")
DOCS = (ROOT / "docs/DOOR_RUN.md").read_text(encoding="utf8")


def test_installer_sets_demo_safe_lifecycle():
    for token in (
        "New-ScheduledTaskTrigger -AtLogOn",
        '$trigger.Delay = "PT30S"',
        "-RestartCount 999",
        "-RestartInterval (New-TimeSpan -Minutes 1)",
        "-ExecutionTimeLimit ([TimeSpan]::Zero)",
        "-AllowStartIfOnBatteries",
        "-DontStopIfGoingOnBatteries",
        "-StartWhenAvailable",
        "-MultipleInstances IgnoreNew",
        "-LogonType Interactive",
        "-RunLevel Highest",
        "-Mode Run -NoMonitor",
    ):
        assert token in SCRIPT, token


def test_install_is_idempotent_backed_up_and_whatif_able():
    assert "SupportsShouldProcess" in SCRIPT
    assert "already matches desired settings; no change" in SCRIPT
    # The previous definition is exported before it is replaced, so rollback
    # is one Register-ScheduledTask -Xml away.
    assert SCRIPT.index("Export-ScheduledTask") < SCRIPT.index("Register-ScheduledTask")
    assert "SmartDoorTaskBackup" in SCRIPT
    assert "Unregister-ScheduledTask" in SCRIPT  # -Mode Remove


def test_preflight_covers_task_power_and_network_drift():
    for token in (
        "RestartCount=",
        "ExecutionTimeLimit=",
        "powercfg /query SCHEME_CURRENT SUB_SLEEP",
        "STANDBYIDLE",
        "HIBERNATEIDLE",
        "Win32_Battery",
        "Get-NetIPInterface",
        "MAC Randomization",
        "BASE_URL",
        "NTP_HOST",
        "door-session.json",
        "exit 1",
        "exit 2",
    ):
        assert token in SCRIPT, token


def test_script_never_changes_machine_or_leaks_secrets():
    # Read-only outside Task Scheduler: no power plan, IP, DHCP, Wi-Fi profile
    # or firewall mutation, and no automatic Network rotation/flash when the
    # DHCP address moves (that stays a supervised manual flow).
    for forbidden in (
        "powercfg /change",
        "powercfg /setactive",
        "Set-NetIPAddress",
        "New-NetIPAddress",
        "Set-NetIPInterface",
        "netsh wlan set",
        "netsh interface",
        "New-NetFirewallRule",
        "WIFI_PASS",
        "TRUST_CA",
        "DEVICE_KEY",
        "private_config.h\" -Value",
    ):
        assert forbidden not in SCRIPT, forbidden
    # door.ps1 is only ever launched as the task action in Run mode; Network
    # and CameraOnly appear solely as printed guidance for a human.
    assert SCRIPT.count("-Mode Run -NoMonitor") == 1
    assert "Start-Process" not in SCRIPT
    assert "& $doorScript" not in SCRIPT and "& .\\scripts\\door.ps1" not in SCRIPT


def test_docs_explain_lifecycle_and_rollback():
    for token in (
        "smartdoor_task.ps1 -Mode Preflight",
        "smartdoor_task.ps1 -Mode Install",
        "PT72H",
        "RestartCount",
        "SmartDoorTaskBackup",
        "-Mode Remove",
    ):
        assert token in DOCS, token
