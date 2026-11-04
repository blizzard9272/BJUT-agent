param([ValidateSet('start','stop','status')][string]$Action='status')
$ErrorActionPreference='Stop'
if(-not $env:BJUT_PYTHON -or -not (Test-Path -LiteralPath $env:BJUT_PYTHON -PathType Leaf)){throw 'Set BJUT_PYTHON to the installed backend interpreter'}
& $env:BJUT_PYTHON -m core.launcher $Action
if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
