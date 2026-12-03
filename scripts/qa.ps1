# QA control for tg-video Mini App on the local (Windows) machine.
# Thin wrapper over scripts/qa.py - same commands, Windows-friendly entry.
#   .\scripts\qa.ps1 up | down | status | reset | test | e2e | visual | report
param(
    [Parameter(Position = 0)][string]$Cmd = "status",
    [int]$Port = 8091,
    [string]$Iter = "3.5.3"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
if (Test-Path $venvPy) {
    $py = $venvPy
} else {
    $py = (Get-Command python).Source   # qa.py bootstraps the venv itself
}
& $py (Join-Path $root "scripts\qa.py") $Cmd --port $Port --iter $Iter
exit $LASTEXITCODE
