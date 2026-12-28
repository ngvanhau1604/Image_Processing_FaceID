# Both launchers use the same interpreter, including on Store Python.
function Resolve-DoorPython {
    $local = Join-Path (Split-Path -Parent $PSScriptRoot) ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $local -PathType Leaf) { return $local }
    $runtime = & py -3.11 -c "import os; from pathlib import Path; print((Path(os.environ['LOCALAPPDATA']) / 'FaceID-SmartDoorRuntime').resolve())"
    if ($LASTEXITCODE -ne 0 -or -not $runtime) { throw "Install Python 3.11 with Windows launcher." }
    return Join-Path $runtime "venv\Scripts\python.exe"
}
