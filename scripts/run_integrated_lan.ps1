# Already-provisioned, camera-only demo. Close the Arduino Serial Monitor first.
param(
    [Parameter(Mandatory=$true)][string]$Address,
    [string]$Port = "COM10",
    [string]$ArduinoCli,
    [switch]$ManualUpload
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run from Administrator PowerShell."
}
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) { throw "Smart Door .venv is missing." }
$data = & $python -B -c "from smartdoor.storage import data_directory; print(data_directory())"
if ($LASTEXITCODE -ne 0 -or -not $data) { throw "Cannot locate Smart Door data." }
$nic = @(Get-NetIPAddress -IPAddress $Address -AddressFamily IPv4 -ErrorAction Stop)
if ($nic.Count -ne 1) { throw "Specify the unique laptop Wi-Fi IPv4 address." }
$network = "$Address/$($nic[0].PrefixLength)"
$firmware = Join-Path $data "firmware\smart_door"
$config = Join-Path $firmware "private_config.h"
$header = [IO.File]::ReadAllText($config)
if ($header -notmatch '(?m)^constexpr int RELAY_PIN = -1;\r?$') {
    throw "This runner is camera-only. Use the camera-only profile and disconnect the relay."
}
$base = 'constexpr char BASE_URL[] = "https://' + $Address + ':8443";'
if (-not $header.Contains($base)) { throw "Provisioned backend URL does not match Wi-Fi IP." }
& $python -B -c "import requests,sys; from smartdoor.storage import data_directory; s=requests.Session(); s.trust_env=False; r=s.get(sys.argv[1],verify=str(data_directory() / 'tls' / 'ca.pem'),timeout=10); r.raise_for_status(); print('HTTPS backend PASS')" "https://${Address}:8443/"
if ($LASTEXITCODE -ne 0) { throw "Start the existing HTTPS backend first." }
$pattern = '(?m)^constexpr char NTP_HOST\[\] = "[^"\r\n]*";\r?$'
if ([regex]::Matches($header, $pattern).Count -ne 1) { throw "Cannot update NTP host safely." }
$replacement = 'constexpr char NTP_HOST[] = "' + $Address + '";'
[IO.File]::WriteAllText($config, [regex]::Replace($header,$pattern,$replacement), ([System.Text.UTF8Encoding]::new($false)))
Copy-Item -LiteralPath (Join-Path $root "firmware\smart_door\smart_door.ino") -Destination $firmware -Force
Copy-Item -LiteralPath (Join-Path $root "firmware\smart_door\defaults.h") -Destination $firmware -Force
Write-Host "Private firmware updated to LAN NTP (relay disabled)."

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
    $clock = Start-Process -FilePath $python -NoNewWindow -PassThru -WorkingDirectory $root -ArgumentList @("-u", "-m", "smartdoor.lan_time", "--host", $Address, "--network", $network)
    Start-Sleep -Seconds 2
    $clock.Refresh()
    if ($clock.HasExited) { throw "LAN time failed to start." }
    if ($ManualUpload) {
        Write-Host "Upload in Arduino IDE (USB CDC Enabled, relay unplugged), then read Serial Monitor."
        Write-Host "Keep this window open; Ctrl+C stops LAN time."
        while (-not $clock.HasExited) { Start-Sleep -Seconds 2; $clock.Refresh() }
    }
    else {
        Write-Host "Uploading camera-only firmware to $Port ..."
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
