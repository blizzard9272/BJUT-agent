param([switch]$CheckOnly)
$projectRoot=(Resolve-Path (Join-Path $PSScriptRoot '../../../..')).Path
& (Join-Path $projectRoot 'scripts/setup/parser.ps1') -CheckOnly:$CheckOnly
if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
