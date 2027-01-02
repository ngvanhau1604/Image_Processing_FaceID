# Windows PowerShell 5.1, one foreground console. Only explicit upload modes flash the board.
param(
    [ValidateSet("Run","Check","Stop","CameraOnly","RelayBench","Network","Logs")]
    [string]$Mode="Run",
    [string]$Address, [string]$Port, [string]$ArduinoCli,
    [switch]$NoMonitor, [switch]$Wifi, [switch]$Trace,
    [ValidateSet("observe","enforce","off")] [string]$LivenessMode="enforce"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
. (Join-Path $PSScriptRoot "door_runtime.ps1")
$python = Resolve-DoorPython
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$data = & $python -B -c "from smartdoor.storage import data_directory; print(data_directory())"
if ($LASTEXITCODE -ne 0 -or -not $data) { throw "Check the configured Smart Door runtime." }
$log = Join-Path $data "lan.log"
$serialLog = Join-Path $data "serial.log"
if ($Mode -eq "Logs") {
    foreach ($file in @($log,$serialLog)) {
        Write-Host $file
        if (Test-Path -LiteralPath $file) { Get-Content -LiteralPath $file -Tail 40 -Encoding UTF8 }
    }
    return
}
$record = Join-Path $data "door-session.json"
$rules = Join-Path $PSScriptRoot "lan_rules.ps1"
if ($Mode -ne "Check") {
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Use Administrator PowerShell for temporary LAN rules."
    }
}
function Stop-DoorSession($session) {
    $id = $session.token
    if ($id -notmatch '^[a-f0-9]{32}$') { throw "Invalid session record." }
    $flag = Join-Path $data "$id.stop"
    [IO.File]::WriteAllText($flag,"stop")
    $child = Get-Process -Id ([int]$session.process) -ErrorAction SilentlyContinue
    if ($child -and $child.StartTime.ToFileTimeUtc().ToString() -eq $session.started) {
        if (-not $child.WaitForExit(120000)) { throw "Still stopping. Check lan.log and retry Stop." }
    }
    & $rules Restore $data $session.address $id
    foreach ($file in @($flag,(Join-Path $data "$id.ready"))) {
        Remove-Item -LiteralPath $file -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $record) {
        $current = Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
        if ($current.token -eq $id) { Remove-Item -LiteralPath $record }
    }
    Write-Host "Session stopped. Temporary rules and clock checked."
}
if ((Test-Path -LiteralPath $record) -and $Mode -ne "Check") {
    $old = Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
    $process = Get-Process -Id ([int]$old.process) -ErrorAction SilentlyContinue
    if ($process -and $process.StartTime.ToFileTimeUtc().ToString() -eq $old.started -and $Mode -ne "Stop") {
        $readyFile = Join-Path $data "$($old.token).ready"
        if (Test-Path -LiteralPath $readyFile) {
            Write-Host "Smart Door running on $($old.address). Stop before flashing or changing network."
            & $python -m smartdoor.lan_ops check $old.address $old.prefix
            if ($LASTEXITCODE -eq 0) { return }
            throw "Existing Smart Door session is not healthy. Run Stop, then retry."
        }
        # A previous session may still be cleaning up after an abrupt stop.
        # Never report success while it is dying: wait for it to exit, then
        # restore its rules below and start a fresh session.
        Write-Host "Previous Smart Door session is cleaning up; waiting up to 30 seconds."
        if (-not $process.WaitForExit(30000)) {
            throw "Previous Smart Door session did not finish cleanup. Check lan.log and retry."
        }
    }
    Stop-DoorSession $old
}
if ($Mode -eq "Stop") { return }
if (-not $Address) {
    $wifiCards = @(Get-NetAdapter -Physical | Where-Object {
        $_.Status -eq "Up" -and ($_.NdisPhysicalMedium -in @(1,9,"Native 802.11","Wireless LAN") -or
            $_.InterfaceDescription -match "Wi-Fi|Wireless|802\.11|WLAN")
    })
    $candidates = @(foreach ($card in $wifiCards) {
        Get-NetIPAddress -InterfaceIndex $card.ifIndex -AddressFamily IPv4 -AddressState Preferred |
            Where-Object { $_.IPAddress -match '^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)' }
    })
    if ($candidates.Count -eq 1) { $Address = $candidates[0].IPAddress }
    else {
        $candidates | Format-Table InterfaceAlias,IPAddress
        throw "Specify -Address with the physical Wi-Fi IPv4 address."
    }
}
$nic = @(Get-NetIPAddress -IPAddress $Address -AddressFamily IPv4)
if ($nic.Count -ne 1) { throw "Expected one local IPv4 address." }
$Address = $nic[0].IPAddress
$prefix = $nic[0].PrefixLength
Write-Host "$($nic[0].InterfaceAlias) $Address/$prefix"
if ($Mode -eq "Network") {
    if (Get-NetTCPConnection -LocalPort 8443 -State Listen -ErrorAction SilentlyContinue) {
        throw "Stop the previous backend first."
    }
    $options = @()
    if ($Wifi) { $options += "--wifi" }
    & $python -m smartdoor.lan_ops network $Address $prefix @options
    if ($LASTEXITCODE -ne 0) { throw "Network update failed. Check the private backup." }
    Write-Host "New private CA. Review it and upload CameraOnly next."
    return
}
$upload = $Mode -in @("CameraOnly","RelayBench")
$ports = @([System.IO.Ports.SerialPort]::GetPortNames())
try { $devices = @(Get-CimInstance Win32_PnPEntity -Filter "PNPClass='Ports'" -ErrorAction Stop) }
catch { $devices = @(); Write-Warning "Cannot query USB devices. Specify -Port if needed." }
$usb = @($devices |
    Where-Object { $_.DeviceID -match '^USB\\VID_(303A|10C4|1A86|0403)' -and $_.Name -match '\(COM\d+\)' } |
    ForEach-Object { if ($_.Name -match '\((COM\d+)\)') { $Matches[1] } } |
    Where-Object { $_ -in $ports } | Select-Object -Unique)
if (-not $Port -and $usb.Count -eq 1) { $Port = $usb[0] }
Write-Host "USB serial candidates: $usb. Selected: $Port"
if ($Mode -eq "Check") {
    & $python -m smartdoor.lan_ops check $Address $prefix --stages
    if ($LASTEXITCODE -ne 0) { throw "Check network settings and LAN services." }
    return
}
if ($Port -and ($Port -notmatch '^COM[0-9]+$' -or $Port -notin $ports)) { throw "Invalid or disconnected COM port." }
if (-not $Port -and ($upload -or ($usb.Count -gt 1 -and -not $NoMonitor))) { throw "Select the ESP32 with -Port COMxx." }
if ($upload) {
    if ($Mode -eq "RelayBench") { Write-Warning "GPIO bench: 4 s ON, minimum 6 s OFF. Keep lock power disconnected." }
    $answer = Read-Host "Confirm ESP32 on $Port, relay wiring and lock power disconnected, and buck 5V output disconnected from ESP32 (never USB + buck together). Type $Port"
    if ($answer -ine $Port) { throw "Upload cancelled." }
}
$token = [guid]::NewGuid().ToString("N")
$ready = Join-Path $data "$token.ready"
$serial = $null
$session = $null
$oldTrace = $env:SMARTDOOR_DEBUG
$oldLiveness = $env:SMARTDOOR_LIVENESS_MODE
$env:SMARTDOOR_LIVENESS_MODE = $LivenessMode
Write-Host "Liveness mode: $LivenessMode (enforce = chan anh gia, mac dinh; observe/off chi khi chon ro)"
if ($Trace) { $env:SMARTDOOR_DEBUG="1" }
try {
    $launch = @("-u","-m","smartdoor.lan_ops","run",$Address,$prefix,"--owner",$PID,"--token",$token)
    $child = Start-Process -FilePath $python -ArgumentList $launch -WorkingDirectory $root -WindowStyle Hidden -PassThru
    $session = @{token=$token; process=$child.Id; started=$child.StartTime.ToFileTimeUtc().ToString(); address=$Address; prefix=$prefix}
    [IO.File]::WriteAllText($record,($session | ConvertTo-Json -Compress))
    $end = (Get-Date).AddSeconds(120)
    while (-not (Test-Path -LiteralPath $ready)) {
        if ($child.HasExited -or (Get-Date) -gt $end) {
            if (Test-Path $log) { Get-Content -LiteralPath $log -Tail 15 }
            throw "Startup failed. Inspect lan.log."
        }
        Start-Sleep -Milliseconds 300
    }
    Write-Host "Startup stage: backend ready."; Write-Host "HTTPS and LAN time verified. https://$($Address):8443/   Ctrl+C to stop."
    if ($upload) {
        & (Join-Path $PSScriptRoot "run_integrated_lan.ps1") -Address $Address -Port $Port -ArduinoCli $ArduinoCli -UploadOnly -RelayBench:($Mode -eq "RelayBench")
        Start-Sleep -Seconds 2
    }
    if (-not $Port -or $NoMonitor) { Write-Host "Serial disabled. Use Check for device status." }
    $last = Get-Date
    while (-not $child.HasExited) {
        if ($Port -and -not $NoMonitor) {
            try {
                if (-not $serial) {
                    $serial = [IO.Ports.SerialPort]::new($Port,115200)
                    $serial.ReadTimeout = 350
                    $serial.DtrEnable = $true
                    $serial.Open()
                    Write-Host "Serial $Port at 115200"
                }
                $line = $serial.ReadLine().Trim()
                if ($line -match '^(request=|cue=|audio_start=|OV3660|Buzzer|Clock|Waiting|Wi-Fi|NTP|Camera|Relay|HTTP|Configuration)') {
                    Write-Host $line
                    [IO.File]::AppendAllText($serialLog,((Get-Date -Format o)+" "+$line+[Environment]::NewLine))
                    if ($line -match 'decision=(GRANTED|DENIED) ') { $last=Get-Date }
                }
            } catch [TimeoutException] { }
            catch {
                if ($serial) { $serial.Dispose(); $serial=$null }
                Write-Warning "Serial unavailable. Close other monitors or reconnect $Port."
                Start-Sleep -Seconds 3
            }
            if (((Get-Date)-$last).TotalSeconds -ge 20) {
                & $python -m smartdoor.lan_ops check $Address $prefix
                $last=Get-Date
            }
        } else { Start-Sleep -Seconds 1 }
    }
} finally {
    if ($serial) { $serial.Dispose() }
    $env:SMARTDOOR_DEBUG = $oldTrace
    $env:SMARTDOOR_LIVENESS_MODE = $oldLiveness
    if ($session) { Stop-DoorSession $session }
}
