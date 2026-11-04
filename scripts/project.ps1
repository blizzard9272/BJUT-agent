param(
    [ValidateSet('build','dev','start','stop','status','setup','parser-check','backup','restore','audit','test','acceptance','package','check-version')]
    [string]$Action = 'status',
    [string]$Config,
    [string]$Python,
    [string]$Environment,
    [switch]$CheckOnly,
    [string[]]$Arguments = @()
)
$ErrorActionPreference='Stop'
$projectRoot=(Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $Config -and $Action -in @('start','stop','status','parser-check','backup','restore')) {
    $defaultConfig=Join-Path $projectRoot 'var/config/personal.local.json'
    if (-not (Test-Path -LiteralPath $defaultConfig -PathType Leaf)) { throw 'Provide -Config or an explicit var/config/personal.local.json' }
    $Config=$defaultConfig
}
if ($Config) {
    $settings=Get-Content -LiteralPath $Config -Raw | ConvertFrom-Json
    foreach ($property in $settings.PSObject.Properties) {
        if ($property.Name -notmatch '^BJUT_[A-Z_]+$' -or $property.Value -isnot [string]) { throw 'Invalid deployment configuration' }
        [Environment]::SetEnvironmentVariable($property.Name,$property.Value,'Process')
    }
}
switch ($Action) {
    'build' { if(-not $env:BJUT_PYTHON){throw 'Set BJUT_PYTHON'}; & $env:BJUT_PYTHON (Join-Path $PSScriptRoot 'release/package_backend.py'); if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}; & npm --prefix (Join-Path $projectRoot 'frontend') run build }
    'dev' { if(-not $env:BJUT_DEV_API_URL){throw 'Set an explicit isolated BJUT_DEV_API_URL'}; & npm --prefix (Join-Path $projectRoot 'frontend') run dev }
    'audit' { if(-not $env:BJUT_PYTHON){throw 'Set BJUT_PYTHON'}; & $env:BJUT_PYTHON (Join-Path $PSScriptRoot 'release/archive_source.py') @Arguments }
    {$_ -in 'package','check-version'} { if(-not $env:BJUT_PYTHON){throw 'Set BJUT_PYTHON'}; & $env:BJUT_PYTHON (Join-Path $PSScriptRoot 'release/package_backend.py') @Arguments }
    'setup' { & (Join-Path $PSScriptRoot 'setup/project.ps1') -Python $Python -Environment $Environment -CheckOnly:$CheckOnly }
    'parser-check' { & (Join-Path $PSScriptRoot 'setup/parser.ps1') -CheckOnly }
    'test' { if(-not $env:BJUT_PYTHON){throw 'Set BJUT_PYTHON'}; & $env:BJUT_PYTHON -m pytest (Join-Path $projectRoot 'backend/tests') @Arguments }
    'acceptance' { if(-not $env:BJUT_PYTHON){throw 'Set BJUT_PYTHON'}; & $env:BJUT_PYTHON (Join-Path $projectRoot 'backend/tests/stage3_acceptance.py') @Arguments }
    {$_ -in 'start','stop','status'} {
        if ($Action -eq 'start' -and $env:BJUT_LOCAL_SERVICES_FILE) {
            if (-not $env:BJUT_PYTHON) { throw 'Set installed BJUT_PYTHON' }
            & $env:BJUT_PYTHON (Join-Path $PSScriptRoot 'ops/local_services.py') start --config $env:BJUT_LOCAL_SERVICES_FILE
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
        & (Join-Path $PSScriptRoot 'dev/backend.ps1') -Action $Action
    }
    {$_ -in 'backup','restore'} { if(-not $env:BJUT_PYTHON -or -not $env:BJUT_INFRA_ROOT -or -not $env:BJUT_RUNTIME_ROOT -or -not $env:BJUT_PG_BIN -or -not $env:BJUT_PG_PORT){throw 'Set installed BJUT_PYTHON and explicit infrastructure/runtime/PG binary/port configuration'}; & $env:BJUT_PYTHON (Join-Path $PSScriptRoot 'ops/asset_backup.py') $Action @Arguments }
}
if ($null -ne $LASTEXITCODE -and $LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
