#requires -Version 5.1
<#
.SYNOPSIS
    One-command launcher for the RepoPilot AI dashboard.

.DESCRIPTION
    Creates a local .venv if needed, installs the project in editable mode with
    its dev/static tools, then serves the dashboard and API. The default
    provider is the offline rule-based reviewer (not an LLM), so no API key or
    model download is required.

.EXAMPLE
    .\start.ps1
    .\start.ps1 -Port 8080
    .\start.ps1 -Provider ollama -Model qwen2.5-coder:7b
#>
[CmdletBinding()]
param(
    [string]$BindHost = '127.0.0.1',
    [int]$Port = 8000,
    [ValidateSet('offline', 'ollama', 'openai')]
    [string]$Provider = 'offline',
    [string]$Model = ''
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$venvDir = Join-Path $PSScriptRoot '.venv'
$venvPython = Join-Path $venvDir 'Scripts\python.exe'
$marker = Join-Path $venvDir '.repopilot-installed'

if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host 'Creating .venv ...'
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv $venvDir
    }
    elseif (Get-Command python -ErrorAction SilentlyContinue) {
        & python -m venv $venvDir
    }
    else {
        throw 'Python 3.11+ was not found. Install it from https://www.python.org/downloads/ and run this script again.'
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPython)) {
        throw 'Could not create .venv. Make sure Python 3.11+ is installed and on PATH.'
    }
}

& $venvPython -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if ($LASTEXITCODE -ne 0) {
    throw 'Python 3.11 or newer is required. Delete .venv and re-run with a supported Python.'
}

if (-not (Test-Path -LiteralPath $marker)) {
    Write-Host 'Installing RepoPilot AI and its dev/static tools (first run only) ...'
    & $venvPython -m pip install --disable-pip-version-check --quiet --upgrade pip
    & $venvPython -m pip install --disable-pip-version-check --quiet -e '.[dev]'
    if ($LASTEXITCODE -ne 0) {
        throw 'Dependency installation failed. Check your network connection and retry.'
    }
    Set-Content -LiteralPath $marker -Value 'installed' -Encoding ascii
}

Write-Host ''
Write-Host "RepoPilot AI dashboard : http://${BindHost}:${Port}"
Write-Host "API documentation      : http://${BindHost}:${Port}/docs"
Write-Host "Review provider        : ${Provider} (offline is rule-based, not an LLM)"
Write-Host 'Press Ctrl+C in this window to stop the server.'
Write-Host ''

$serveArgs = @('serve', '--host', $BindHost, '--port', $Port, '--provider', $Provider)
if ($Model) {
    $serveArgs += @('--model', $Model)
}
& $venvPython -m repopilot @serveArgs
exit $LASTEXITCODE
