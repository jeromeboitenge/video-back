# Set up (first run) and start the Frameforge API for local development on Windows.
#   powershell -ExecutionPolicy Bypass -File backend\scripts\dev.ps1
#   $env:SKIP_INSTALL=1; .\backend\scripts\dev.ps1
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')

$python = if ($env:PYTHON) { $env:PYTHON } else { 'py' }
if (-not (Test-Path '.venv\Scripts\python.exe')) {
    Write-Host 'Creating virtual environment (.venv)...'
    if ($python -eq 'py') { & py -3 -m venv .venv } else { & $python -m venv .venv }
}
$venvPython = '.venv\Scripts\python.exe'
if (-not $env:SKIP_INSTALL) {
    & $venvPython -m pip install --quiet --upgrade pip
    & $venvPython -m pip install --quiet -e '.[dev,postgres]'
}
if (-not (Test-Path '.env')) {
    Write-Host 'No backend\.env found; using defaults (SQLite, .\media, .\renders). Copy .env.example to .env to customise.'
}
& $venvPython -m alembic upgrade head
$hostName = if ($env:HOST) { $env:HOST } else { '127.0.0.1' }
$port = if ($env:PORT) { $env:PORT } else { '8000' }
& $venvPython -m uvicorn app.main:app --reload --host $hostName --port $port
