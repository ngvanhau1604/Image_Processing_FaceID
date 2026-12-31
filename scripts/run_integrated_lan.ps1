# Already-provisioned LAN demo. Camera-only by default. Close Serial Monitor first.
param(
    [Parameter(Mandatory=$true)][string]$Address,
    [string]$Port = "COM10",
    [string]$ArduinoCli,
    [switch]$ManualUpload,
    [switch]$UploadOnly,
    [switch]$RelayBench
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run from Administrator PowerShell."
}
. (Join-Path $PSScriptRoot "door_runtime.ps1")
$python = Resolve-DoorPython
if (-not (Test-Path -LiteralPath $python)) { throw "Run start_demo.ps1 -Mode Check first." }
Write-Host "Smart Door Python: $python"
if (-not $ManualUpload -and ($Port -notmatch '^COM[0-9]+$' -or $Port -notin [System.IO.Ports.SerialPort]::GetPortNames())) {
    throw "COM port unavailable. Check [System.IO.Ports.SerialPort]::GetPortNames() and specify -Port."
}
$data = & $python -B -c "from smartdoor.storage import data_directory; print(data_directory())"
if ($LASTEXITCODE -ne 0 -or -not $data) { throw "Cannot locate Smart Door data." }
$nic = @(Get-NetIPAddress -IPAddress $Address -AddressFamily IPv4 -ErrorAction Stop)
if ($nic.Count -ne 1) { throw "Specify the unique laptop Wi-Fi IPv4 address." }
$network = "$Address/$($nic[0].PrefixLength)"
$firmware = Join-Path $data "firmware\smart_door"
$config = Join-Path $firmware "private_config.h"
$header = [IO.File]::ReadAllText($config)
# Only the existing Hau OV3660 pin map and the bench-verified GPIO21 HIGH
# are supported by this convenience runner. Never auto-enable another pin.
$relayPinPattern = '(?m)^constexpr int RELAY_PIN = (-1|21);\r?$'
$relayPolarityPattern = '(?m)^constexpr bool RELAY_ACTIVE_HIGH = (true|false);\r?$'
if ([regex]::Matches($header, $relayPinPattern).Count -ne 1 -or
    [regex]::Matches($header, $relayPolarityPattern).Count -ne 1) {
    throw "Unsupported private relay configuration. Use explicit hardware provisioning."
}
if ($RelayBench) {
    $profile = Get-Content -Raw -LiteralPath (Join-Path $root "firmware\hau-ov3660.camera.json") | ConvertFrom-Json
    $camera = $profile.camera
    $pins = @($camera.d0, $camera.d1, $camera.d2, $camera.d3, $camera.d4, $camera.d5, $camera.d6, $camera.d7,
              $camera.xclk, $camera.pclk, $camera.vsync, $camera.href, $camera.sda, $camera.scl, $camera.pwdn, $camera.reset)
    $expected = 'constexpr int CAM_PINS[16] = {' + ($pins -join ',') + '};'
    if ($pins -contains 21 -or -not $header.Contains($expected)) {
        throw "GPIO21 bench mode requires the verified Hau camera pin map."
    }
    $confirmation = Read-Host "Disconnect relay wiring, LY-03 power and buck 5V output from ESP32 (never USB + buck together) before flashing. Type BENCH to confirm"
    if ($confirmation -cne "BENCH") { throw "Bench upload cancelled." }
    $header = [regex]::Replace($header, $relayPinPattern, 'constexpr int RELAY_PIN = 21;')
    $header = [regex]::Replace($header, $relayPolarityPattern, 'constexpr bool RELAY_ACTIVE_HIGH = true;')
    $mode = "GPIO21 active-HIGH bench (relay and lock unplugged during flash)"
} else {
    if ($header -notmatch '(?m)^constexpr int RELAY_PIN = -1;\r?$') {
        $confirmation = Read-Host "Disconnect relay wiring, LY-03 power and buck 5V output from ESP32 (never USB + buck together) before returning to camera-only. Type CAMERA to confirm"
        if ($confirmation -cne "CAMERA") { throw "Camera-only upload cancelled." }
    }
    $header = [regex]::Replace($header, $relayPinPattern, 'constexpr int RELAY_PIN = -1;')
    $header = [regex]::Replace($header, $relayPolarityPattern, 'constexpr bool RELAY_ACTIVE_HIGH = false;')
    $mode = "camera-only (relay disabled)"
}
$base = 'constexpr char BASE_URL[] = "https://' + $Address + ':8443";'
if (-not $header.Contains($base)) { throw "Provisioned backend URL does not match Wi-Fi IP." }
& $python -B -c "import requests,sys; from smartdoor.storage import data_directory; s=requests.Session(); s.trust_env=False; r=s.get(sys.argv[1],verify=str(data_directory() / 'tls' / 'ca.pem'),timeout=10); r.raise_for_status(); print('HTTPS backend PASS')" "https://${Address}:8443/"
if ($LASTEXITCODE -ne 0) { throw "Start the existing HTTPS backend first." }
$pattern = '(?m)^constexpr char NTP_HOST\[\] = "[^"\r\n]*";\r?$'
if ([regex]::Matches($header, $pattern).Count -ne 1) { throw "Cannot update NTP host safely." }
$replacement = 'constexpr char NTP_HOST[] = "' + $Address + '";'
$backup = Join-Path $data ("backups\" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $backup -Force | Out-Null
Copy-Item -LiteralPath $config -Destination $backup
Write-Host "Private header backup: $backup"
if ($UploadOnly) {
    $originalFirmware = $firmware
    $firmware = Join-Path $data "firmware\staged\smart_door"
    New-Item -ItemType Directory -Path $firmware -Force | Out-Null
    $config = Join-Path $firmware "private_config.h"
}
[IO.File]::WriteAllText($config, [regex]::Replace($header,$pattern,$replacement), ([System.Text.UTF8Encoding]::new($false)))
Copy-Item -LiteralPath (Join-Path $root "firmware\smart_door\smart_door.ino") -Destination $firmware -Force
Copy-Item -LiteralPath (Join-Path $root "firmware\smart_door\defaults.h") -Destination $firmware -Force
Copy-Item -LiteralPath (Join-Path $root "firmware\smart_door\buzzer.h") -Destination $firmware -Force
Copy-Item -LiteralPath (Join-Path $root "firmware\smart_door\transport.h") -Destination $firmware -Force
if ($header -match '(?m)^#define DOOR_BUZZER_PIN \(\d+\)') {
    Write-Host "Buzzer enabled by verified private profile."
} else {
    Write-Host "Buzzer log only. No audio GPIO enabled."
}
Write-Host "Private firmware updated to LAN NTP: $mode."

if (-not $ArduinoCli -and -not $ManualUpload) {
    $found = Get-Command arduino-cli.exe -ErrorAction SilentlyContinue
    if ($found) { $ArduinoCli = $found.Source }
    else {
        $roots = @((Join-Path $env:ProgramFiles "Arduino IDE"), (Join-Path $env:LOCALAPPDATA "Programs\Arduino IDE"))
        $roots += @(Get-Process -Name "Arduino IDE" -ErrorAction SilentlyContinue |
            Where-Object { $_.Path } | ForEach-Object { Split-Path -Parent $_.Path })
        foreach ($candidateRoot in ($roots | Select-Object -Unique)) {
            $candidate = Join-Path $candidateRoot "resources\app\lib\backend\resources\arduino-cli.exe"
            if (Test-Path -LiteralPath $candidate) { $ArduinoCli = $candidate; break }
        }
    }
}
if (-not $ArduinoCli -or $ManualUpload) {
    if ($UploadOnly) { throw "Arduino CLI missing. Specify -ArduinoCli." }
    $ManualUpload = $true
    Write-Host "Manual upload mode: open the updated smart_door.ino in Arduino IDE."
    Invoke-Item $firmware
}
else {
    $cliArgs = @()
    $cliConfig = Join-Path $env:USERPROFILE ".arduinoIDE\arduino-cli.yaml"
    if (Test-Path -LiteralPath $cliConfig) { $cliArgs = @("--config-file", $cliConfig) }
    $fqbn = "esp32:esp32:esp32s3:FlashSize=16M,PSRAM=opi,USBMode=hwcdc,CDCOnBoot=cdc"
    $build = Join-Path $data "firmware\lan-build"
    Write-Host "Compiling in private directory..."
    & $ArduinoCli @cliArgs compile --fqbn $fqbn --build-path $build $firmware
    if ($LASTEXITCODE -ne 0) { throw "Compile failed; uploaded firmware and Windows Time are unchanged." }
}
if ($UploadOnly) {
    & $ArduinoCli @cliArgs upload --fqbn $fqbn --port $Port --build-path $build $firmware
    if ($LASTEXITCODE -ne 0) { throw "Upload failed. Check the board and port." }
    foreach ($file in @("smart_door.ino","defaults.h","buzzer.h","transport.h","private_config.h")) {
        Copy-Item -LiteralPath (Join-Path $firmware $file) -Destination $originalFirmware -Force
    }
    return
}
$clock = $null
$restoreTime = $false
$rule = "SmartDoor-LAN-Time-" + [guid]::NewGuid().ToString("N")
try {
    $restoreTime = (Get-Service W32Time).Status -eq "Running"
    if ($restoreTime) { Stop-Service W32Time -ErrorAction Stop }
    $ruleArgs = @{
        Name=$rule; DisplayName="Smart Door temporary LAN time"
        Direction="Inbound"; Action="Allow"; Protocol="UDP"; LocalPort=123
        LocalAddress=$Address; RemoteAddress="LocalSubnet"; InterfaceAlias=$nic[0].InterfaceAlias
        Profile="Any"
    }
    New-NetFirewallRule @ruleArgs | Out-Null
    $clock = Start-Process -FilePath $python -WindowStyle Hidden -PassThru -WorkingDirectory $root -ArgumentList @("-u", "-m", "smartdoor.lan_time", "--host", $Address, "--network", $network)
    Start-Sleep -Seconds 2
    $clock.Refresh()
    if ($clock.HasExited) { throw "LAN time failed to start." }
    if ($ManualUpload) {
        Write-Host "Upload in Arduino IDE (USB CDC Enabled, relay unplugged), then read Serial Monitor."
        Write-Host "Keep this window open; Ctrl+C stops LAN time."
        while (-not $clock.HasExited) { Start-Sleep -Seconds 2; $clock.Refresh() }
    }
    else {
        Write-Host "Uploading $mode firmware to $Port ..."
        & $ArduinoCli @cliArgs upload --fqbn $fqbn --port $Port --build-path $build $firmware
        if ($LASTEXITCODE -ne 0) { throw "Upload failed. Check that Serial Monitor is closed and COM port matches." }
        Write-Host "Monitoring at 115200. Ctrl+C stops LAN time and restores Windows Time."
        & $ArduinoCli @cliArgs monitor --port $Port --fqbn $fqbn --config "baudrate=115200"
        if ($LASTEXITCODE -ne 0) { throw "Serial monitor failed." }
    }
}
finally {
    if ($clock -and -not $clock.HasExited) { & taskkill.exe /PID $clock.Id /T /F | Out-Null }
    Remove-NetFirewallRule -Name $rule -ErrorAction SilentlyContinue
    if ($restoreTime) { Start-Service W32Time }
    Write-Host "Temporary LAN time stopped; firewall rule removed; Windows Time restored if previously running."
}
