param(
    [ValidateSet('start','stop','status','reset')][string]$Action = 'start',
    [ValidateRange(1024,65535)][int]$Port = 8088,
    [switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
& "$projectRoot\backend\.venv\Scripts\python.exe" "$PSScriptRoot\demo.py" $Action --port $Port $(if ($CheckOnly) { '--check-only' })
exit $LASTEXITCODE
