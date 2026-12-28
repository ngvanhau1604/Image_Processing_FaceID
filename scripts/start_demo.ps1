param(
    [ValidateSet("Web", "Webcam", "ESP", "Check", "Capture", "Replay", "Lan")]
    [string]$Mode = "Web",
    [int]$Camera = 0,
    [string]$Address,
    [string[]]$Options = @()
)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot "door_runtime.ps1")
$python = Resolve-DoorPython
$env:PYTHONUTF8 = "1"
$venv = Split-Path -Parent (Split-Path -Parent $python)
$stamp = Join-Path $venv "requirements.sha256"
$local = $venv -eq (Join-Path (Get-Location).Path ".venv")
Write-Host "Smart Door Python: $python"

function Run-Python {
    & $python @args
    if ($LASTEXITCODE -ne 0) { throw "Python exited with code $LASTEXITCODE" }
}
if (-not (Test-Path -LiteralPath $python)) {
    & py -3.11 -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "Install Python 3.11 and its Windows launcher." }
}
$expected = (Get-FileHash -LiteralPath "requirements-smartdoor.txt" -Algorithm SHA256).Hash
if (-not $local) {
    $stamp = Join-Path (Split-Path -Parent $venv) "requirements.sha256"
}
if ($local) {
    & $python -c "import fastapi, cv2, sqlalchemy, uvicorn, psutil, requests, PIL, cryptography, dotenv"
    if ($LASTEXITCODE -ne 0) { throw "Repair .venv with .\.venv\Scripts\python.exe -m pip install -r requirements-smartdoor.txt" }
} elseif (-not (Test-Path -LiteralPath $stamp) -or (Get-Content -Raw -LiteralPath $stamp).Trim() -ne $expected) {
    Run-Python -m pip install -r requirements-smartdoor.txt
    Set-Content -LiteralPath $stamp -Value $expected
}
if ($Mode -eq "Capture") {
    if (-not $Address) { throw "Provide -Address with the camera IP." }
    Run-Python -m smartdoor.capture $Address @Options
    exit 0
}
$probe = @'
from smartdoor.storage import data_directory
from smartdoor.vision import Vision
import cv2
try:
    Vision(data_directory() / 'models').load()
except (OSError, ValueError, cv2.error):
    raise SystemExit(1)
'@
& $python -c $probe
if ($LASTEXITCODE -ne 0) { Run-Python -m smartdoor.models }
if ($Mode -eq "Replay") { Run-Python -m smartdoor.replay @Options; exit 0 }
if ($Mode -eq "Check") {
    Run-Python -m smartdoor.preflight
    exit 0
}
if ($Mode -eq "Lan") {
    if (-not $Address) { throw "Provide the laptop Wi-Fi IPv4 using -Address." }
    $nic = @(Get-NetIPAddress -IPAddress $Address -AddressFamily IPv4 -ErrorAction Stop)
    if ($nic.Count -ne 1) { throw "Expected a unique local IPv4." }
    Run-Python -m smartdoor.preflight --address $Address
    $data = & $python -c "from smartdoor.storage import data_directory; print(data_directory())"
    if ($LASTEXITCODE -ne 0 -or -not $data) { throw "Cannot resolve Smart Door data." }
    Write-Host "https://${Address}:8443/ (Ctrl+C to stop)"
    Run-Python scripts/run_web.py --host $Address --port 8443 --cert (Join-Path $data 'tls/server.pem') --key (Join-Path $data 'tls/server.key')
    exit 0
}
& $python -c "from smartdoor.storage import Store,data_directory; s=Store(data_directory()); c=s.engine.raw_connection(); print(s.folder); raise SystemExit(0 if c.driver_connection.execute('select 1 from accounts limit 1').fetchone() else 1)"
if ($LASTEXITCODE -ne 0) { Run-Python -m smartdoor.setup }
if ($Mode -eq "ESP") {
    if (-not $Address) { throw "Provide -Address with the camera IP." }
    Run-Python -m smartdoor.simulator --esp $Address
} elseif ($Mode -eq "Webcam") {
    Run-Python -m smartdoor.simulator --camera $Camera
} else {
    Write-Host "Smart Door IoT: http://127.0.0.1:8000"
    Run-Python scripts/run_web.py
}
