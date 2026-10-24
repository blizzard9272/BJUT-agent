param(
  [ValidateSet('start','stop','status','budget')][string]$Action = 'start',
  [ValidateRange(1024,65535)][int]$Port = 8092
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
& "$projectRoot\backend\.venv\Scripts\python.exe" "$PSScriptRoot\rag_demo.py" $Action --port $Port
exit $LASTEXITCODE
