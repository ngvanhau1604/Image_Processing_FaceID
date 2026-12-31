# Windows PowerShell 5.1. Lifecycle guard for the Smart Door backend.
#
# Why this exists: the SmartDoorRun scheduled task used to be created by hand,
# outside the repo, so it kept every Task Scheduler default: no trigger (never
# starts after reboot/logon), RestartCount 0 (one crash = down until a human
# notices), ExecutionTimeLimit PT72H (Windows kills the backend after 3 days),
# and DisallowStartIfOnBatteries/StopIfGoingOnBatteries (unplugging the laptop
# stops the door). This script installs the task idempotently with demo-safe
# settings and provides a read-only preflight for task/power/network drift.
#
# It never changes power plans, IP/DHCP/MAC settings, Wi-Fi profiles, firmware
# or the private config, and never runs door.ps1 -Mode Network. An IP change
# still needs the manual, supervised Network + CameraOnly flow in DOOR_RUN.md;
# preflight only reports the mismatch early instead of failing silently.
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [ValidateSet("Preflight", "Install", "Remove")]
    [string]$Mode = "Preflight",
    # Optional: pin the backend IPv4. Default: door.ps1 auto-detects the single
    # physical Wi-Fi IPv4 at start time. Pinning a stale DHCP address makes
    # every restart fail, so only pin an address that is reserved/static.
    [string]$Address,
    [string]$TaskName = "SmartDoorRun",
    [switch]$StartNow
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$doorScript = Join-Path $PSScriptRoot "door.ps1"
$script:Warnings = @()
$script:Failures = @()

function Write-Check($Level, $Message) {
    Write-Host "[$Level] $Message"
    if ($Level -eq "WARN") { $script:Warnings += $Message }
    if ($Level -eq "FAIL") { $script:Failures += $Message }
}

function Get-DesiredTask {
    $arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$doorScript`" -Mode Run -NoMonitor"
    if ($Address) { $arguments += " -Address $Address" }
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arguments `
        -WorkingDirectory $root
    $user = "$env:USERDOMAIN\$env:USERNAME"
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    # Give Wi-Fi/DHCP a head start; restart-on-failure covers slower joins.
    $trigger.Delay = "PT30S"
    # RestartCount/Interval: door.ps1 exits non-zero when Wi-Fi is not up yet,
    # the address is ambiguous, or the firmware config IP no longer matches.
    # Retrying every minute self-heals the first two; the third keeps failing
    # loudly in lan.log until a human runs Network + CameraOnly.
    # ExecutionTimeLimit zero = unlimited (PT0S), removing the 72h kill.
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries -StartWhenAvailable -DontStopOnIdleEnd `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    # Interactive + Highest: door.ps1 needs Administrator for its temporary
    # LAN firewall rules, and the demo runs in the logged-on user's session.
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive `
        -RunLevel Highest
    return @{ Action = $action; Trigger = $trigger; Settings = $settings
              Principal = $principal; Arguments = $arguments }
}

function Get-TaskDrift($Existing, $Desired) {
    $drift = @()
    $action = @($Existing.Actions)[0]
    if (-not $action -or $action.Execute -notmatch 'powershell\.exe$') {
        $drift += "action executable is not powershell.exe"
    } elseif ($action.Arguments -ne $Desired.Arguments) {
        $drift += "action arguments differ: $($action.Arguments)"
    }
    $triggers = @($Existing.Triggers)
    if ($triggers.Count -ne 1 -or $triggers[0].CimClass.CimClassName -ne "MSFT_TaskLogonTrigger") {
        $drift += "no single AtLogOn trigger (backend will not start after reboot/logon)"
    } elseif ($triggers[0].Delay -ne "PT30S") {
        $drift += "logon delay is '$($triggers[0].Delay)', expected PT30S"
    }
    $s = $Existing.Settings
    if ($s.RestartCount -ne 999) { $drift += "RestartCount=$($s.RestartCount), expected 999" }
    if ($s.RestartInterval -ne "PT1M") { $drift += "RestartInterval=$($s.RestartInterval), expected PT1M" }
    if ($s.ExecutionTimeLimit -ne "PT0S") {
        $drift += "ExecutionTimeLimit=$($s.ExecutionTimeLimit), expected PT0S (unlimited)"
    }
    if ($s.DisallowStartIfOnBatteries) { $drift += "DisallowStartIfOnBatteries=true" }
    if ($s.StopIfGoingOnBatteries) { $drift += "StopIfGoingOnBatteries=true" }
    if ($s.MultipleInstances -ne "IgnoreNew") { $drift += "MultipleInstances=$($s.MultipleInstances)" }
    if (-not $s.StartWhenAvailable) { $drift += "StartWhenAvailable=false" }
    if ($Existing.Principal.LogonType -ne "Interactive") {
        $drift += "LogonType=$($Existing.Principal.LogonType), expected Interactive"
    }
    if ($Existing.Principal.RunLevel -ne "Highest") {
        $drift += "RunLevel=$($Existing.Principal.RunLevel), expected Highest"
    }
    return $drift
}

function Test-Task {
    $desired = Get-DesiredTask
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $existing) {
        Write-Check "FAIL" "Task '$TaskName' does not exist; backend will not start after logon."
        return
    }
    $drift = @(Get-TaskDrift $existing $desired)
    if ($drift.Count -eq 0) {
        Write-Check "OK" "Task '$TaskName' matches desired lifecycle settings (state=$($existing.State))."
    } else {
        foreach ($item in $drift) { Write-Check "WARN" "Task '$TaskName' drift: $item" }
        Write-Check "WARN" "Fix with: .\scripts\smartdoor_task.ps1 -Mode Install (Administrator)."
    }
}

function Test-Power {
    # Read-only: report sleep timeouts, never change the power plan.
    $sleepSettings = @(@{ Id = "STANDBYIDLE"; Label = "sleep" },
                       @{ Id = "HIBERNATEIDLE"; Label = "hibernate" })
    foreach ($setting in $sleepSettings) {
        $output = & powercfg /query SCHEME_CURRENT SUB_SLEEP $setting.Id 2>$null | Out-String
        $ac = [regex]::Match($output, 'AC Power Setting Index:\s*0x([0-9a-fA-F]+)')
        $dc = [regex]::Match($output, 'DC Power Setting Index:\s*0x([0-9a-fA-F]+)')
        if (-not $ac.Success -or -not $dc.Success) {
            Write-Check "WARN" "Cannot parse $($setting.Label) timeout from powercfg (locale?); check manually."
            continue
        }
        $acSeconds = [Convert]::ToInt64($ac.Groups[1].Value, 16)
        $dcSeconds = [Convert]::ToInt64($dc.Groups[1].Value, 16)
        if ($acSeconds -ne 0) {
            Write-Check "WARN" "AC $($setting.Label) after ${acSeconds}s: plugged-in demo can still $($setting.Label)."
        } else {
            Write-Check "OK" "AC $($setting.Label): never."
        }
        if ($dcSeconds -ne 0) {
            Write-Check "WARN" "DC $($setting.Label) after ${dcSeconds}s: unplugging stops backend/ESP frames. Keep AC connected."
        } else {
            Write-Check "OK" "DC $($setting.Label): never."
        }
    }
    try {
        $battery = @(Get-CimInstance Win32_Battery -ErrorAction Stop)
        if ($battery.Count -eq 0) {
            Write-Check "OK" "No battery reported (desktop/VM); battery task settings are moot."
        } elseif ($battery[0].BatteryStatus -eq 1) {
            Write-Check "WARN" "Laptop is currently on battery (discharging)."
        } else {
            Write-Check "OK" "Laptop is on AC power."
        }
    } catch {
        Write-Check "WARN" "Cannot query battery state: $($_.Exception.Message)"
    }
}

function Get-WifiCandidates {
    $cards = @(Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Where-Object {
        $_.Status -eq "Up" -and ($_.NdisPhysicalMedium -in @(1, 9, "Native 802.11", "Wireless LAN") -or
            $_.InterfaceDescription -match "Wi-Fi|Wireless|802\.11|WLAN")
    })
    $found = @()
    foreach ($card in $cards) {
        $addresses = @(Get-NetIPAddress -InterfaceIndex $card.ifIndex -AddressFamily IPv4 `
            -AddressState Preferred -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -match '^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)' })
        foreach ($entry in $addresses) {
            $found += @{ Card = $card; Address = $entry.IPAddress; Prefix = $entry.PrefixLength }
        }
    }
    return $found
}

function Test-Network($Candidates) {
    if ($Candidates.Count -eq 0) {
        Write-Check "FAIL" "No physical Wi-Fi IPv4 address; door.ps1 cannot pick a backend address."
        return
    }
    if ($Candidates.Count -gt 1) {
        $list = ($Candidates | ForEach-Object { "$($_.Card.Name)=$($_.Address)" }) -join ", "
        Write-Check "WARN" "Multiple Wi-Fi IPv4 candidates ($list); pin one with -Address at Install."
    }
    foreach ($candidate in $Candidates) {
        $name = $candidate.Card.Name
        Write-Check "OK" "Wi-Fi '$name' IPv4 $($candidate.Address)/$($candidate.Prefix), MAC $($candidate.Card.MacAddress)."
        # Locally administered bit: second hex digit 2/6/A/E means the MAC in
        # use is randomized, so a DHCP reservation keyed to it will not hold.
        if ($candidate.Card.MacAddress -match '^[0-9A-Fa-f][26AEae]-') {
            Write-Check "WARN" "MAC on '$name' looks randomized; DHCP lease/IP can change on reconnect."
        }
        try {
            $interface = Get-NetIPInterface -InterfaceIndex $candidate.Card.ifIndex `
                -AddressFamily IPv4 -ErrorAction Stop
            if ($interface.Dhcp -eq "Enabled") {
                Write-Check "WARN" "DHCP enabled on '$name': IP can change; use a DHCP reservation or demo AP/hotspot."
            } else {
                Write-Check "OK" "Static IP on '$name' (DHCP disabled)."
            }
        } catch {
            Write-Check "WARN" "Cannot query DHCP state on '$name': $($_.Exception.Message)"
        }
    }
    # Per-profile MAC randomization survives turning the global switch off.
    $interfaces = & netsh wlan show interfaces 2>$null | Out-String
    $ssid = [regex]::Match($interfaces, '(?m)^\s*SSID\s*:\s*(.+?)\s*$')
    if ($ssid.Success) {
        $profile = & netsh wlan show profile "name=$($ssid.Groups[1].Value)" 2>$null | Out-String
        $random = [regex]::Match($profile, 'MAC Randomization\s*:\s*(\w+)')
        if ($random.Success -and $random.Groups[1].Value -eq "Enabled") {
            Write-Check "WARN" "Profile '$($ssid.Groups[1].Value)' has MAC Randomization Enabled (per-profile, global Off is not enough)."
        } elseif ($random.Success) {
            Write-Check "OK" "Profile '$($ssid.Groups[1].Value)' MAC Randomization: $($random.Groups[1].Value)."
        } else {
            Write-Check "WARN" "Cannot parse MAC Randomization for profile '$($ssid.Groups[1].Value)'; check Wi-Fi settings manually."
        }
    }
    if ($Address -and $Address -notin @($Candidates | ForEach-Object { $_.Address })) {
        Write-Check "FAIL" "Pinned -Address $Address is not a current Wi-Fi IPv4; every task restart will fail."
    }
}

function Test-FirmwareAndSession($Candidates) {
    # Only BASE_URL/NTP_HOST are read; secrets in the header are never printed.
    try {
        . (Join-Path $PSScriptRoot "door_runtime.ps1")
        $python = Resolve-DoorPython
        $data = & $python -B -c "from smartdoor.storage import data_directory; print(data_directory())"
        if ($LASTEXITCODE -ne 0 -or -not $data) { throw "data_directory() failed" }
    } catch {
        Write-Check "WARN" "Cannot resolve Smart Door data directory: $($_.Exception.Message)"
        return
    }
    $current = @($Candidates | ForEach-Object { $_.Address })
    $header = Join-Path $data "firmware\smart_door\private_config.h"
    if (Test-Path -LiteralPath $header) {
        $text = Get-Content -LiteralPath $header -Raw -Encoding UTF8
        $base = [regex]::Match($text, 'BASE_URL\[\] = "https://([0-9.]+):8443"')
        $ntp = [regex]::Match($text, 'NTP_HOST\[\] = "([0-9.]+)"')
        if ($base.Success -and $ntp.Success) {
            if ($base.Groups[1].Value -in $current -and $ntp.Groups[1].Value -eq $base.Groups[1].Value) {
                Write-Check "OK" "Firmware BASE_URL/NTP_HOST match current Wi-Fi IP $($base.Groups[1].Value)."
            } else {
                Write-Check "FAIL" ("Firmware expects $($base.Groups[1].Value) but Wi-Fi is " +
                    "$($current -join ', '): ESP frames will not arrive. Supervised fix only: " +
                    "door.ps1 -Mode Stop, -Mode Network, then CameraOnly flash (lock power off).")
            }
        } else {
            Write-Check "WARN" "Cannot parse BASE_URL/NTP_HOST from private_config.h."
        }
    } else {
        Write-Check "WARN" "private_config.h not found under data directory; firmware IP unverified."
    }
    $record = Join-Path $data "door-session.json"
    if (Test-Path -LiteralPath $record) {
        try {
            $session = Get-Content -LiteralPath $record -Raw -Encoding UTF8 | ConvertFrom-Json
            $process = Get-Process -Id ([int]$session.process) -ErrorAction SilentlyContinue
            if ($process -and $session.address -notin $current) {
                Write-Check "FAIL" "Running backend is bound to $($session.address), not a current Wi-Fi IP; web/ESP will time out."
            } elseif ($process) {
                Write-Check "OK" "Running backend session bound to $($session.address)."
            } else {
                Write-Check "WARN" "Stale door-session.json (process gone); door.ps1 Stop/Run cleans it up."
            }
        } catch {
            Write-Check "WARN" "Cannot parse door-session.json: $($_.Exception.Message)"
        }
    } else {
        Write-Check "WARN" "No door-session.json: backend not running (or data directory differs)."
    }
}

if ($Address) {
    $parsed = $null
    $valid = [System.Net.IPAddress]::TryParse($Address, [ref]$parsed) -and
        $Address -match '^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)'
    if (-not $valid) { throw "Provide -Address with a private LAN IPv4 address." }
    $Address = $parsed.ToString()
}
if (-not (Test-Path -LiteralPath $doorScript)) { throw "door.ps1 not found next to this script." }

if ($Mode -eq "Preflight") {
    Test-Task
    Test-Power
    $candidates = @(Get-WifiCandidates)
    Test-Network $candidates
    Test-FirmwareAndSession $candidates
    Write-Host "Preflight: $($script:Failures.Count) failure(s), $($script:Warnings.Count) warning(s)."
    Write-Host "Backend health itself: .\scripts\door.ps1 -Mode Check"
    if ($script:Failures.Count -gt 0) { exit 1 }
    if ($script:Warnings.Count -gt 0) { exit 2 }
    exit 0
}

if ($Mode -eq "Remove") {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $existing) { Write-Host "Task '$TaskName' already absent; nothing to remove."; return }
    if ($PSCmdlet.ShouldProcess($TaskName, "Unregister scheduled task")) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Task '$TaskName' removed. A running backend is not stopped; use door.ps1 -Mode Stop."
    }
    return
}

# Install: idempotent. Identical definition = no change; drift = back up the
# old definition to XML first, then replace it. A running instance keeps the
# old definition until its next start, so installing never disturbs a demo.
$principal = [Security.Principal.WindowsPrincipal]::new(
    [Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Use Administrator PowerShell to install the task (door.ps1 needs it for LAN rules)."
}
$desired = Get-DesiredTask
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing -and @(Get-TaskDrift $existing $desired).Count -eq 0) {
    Write-Host "Task '$TaskName' already matches desired settings; no change."
} elseif ($PSCmdlet.ShouldProcess($TaskName, "Register scheduled task (AtLogOn, restart on failure)")) {
    if ($existing) {
        $backupDir = Join-Path $env:LOCALAPPDATA "SmartDoorTaskBackup"
        New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
        $backup = Join-Path $backupDir ("$TaskName-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".xml")
        Export-ScheduledTask -TaskName $TaskName | Set-Content -LiteralPath $backup -Encoding Unicode
        Write-Host "Previous task definition backed up to $backup"
        Write-Host "Rollback: Register-ScheduledTask -TaskName $TaskName -Xml (Get-Content -Raw '$backup') -Force"
    }
    Register-ScheduledTask -TaskName $TaskName -Action $desired.Action `
        -Trigger $desired.Trigger -Settings $desired.Settings `
        -Principal $desired.Principal -Force | Out-Null
    $installed = Get-ScheduledTask -TaskName $TaskName
    $drift = @(Get-TaskDrift $installed $desired)
    if ($drift.Count -gt 0) {
        Write-Warning "Installed task still drifts: $($drift -join '; ')"
    } else {
        Write-Host "Task '$TaskName' installed: AtLogOn+30s, restart 999x/1min, no time limit, battery-safe."
    }
}
if ($StartNow -and -not $WhatIfPreference) {
    $state = (Get-ScheduledTask -TaskName $TaskName).State
    if ($state -eq "Running") {
        Write-Host "Task '$TaskName' already running; not starting a second instance."
    } elseif ($PSCmdlet.ShouldProcess($TaskName, "Start scheduled task now")) {
        Start-ScheduledTask -TaskName $TaskName
        Write-Host "Task '$TaskName' started. Verify: .\scripts\door.ps1 -Mode Check"
    }
}
