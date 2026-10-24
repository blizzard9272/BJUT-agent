param(
    [ValidateSet('start', 'status', 'stop')]
    [string]$Action = 'status'
)

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..\..')).Path
$python = Join-Path $projectRoot 'backend\.venv\Scripts\python.exe'
$launcher = Join-Path $PSScriptRoot '..\app\launcher.py'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'BJUT-agent Python runtime is unavailable.'
}
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    throw 'P3.3 launcher is unavailable.'
}
& $python $launcher $Action
exit $LASTEXITCODE
