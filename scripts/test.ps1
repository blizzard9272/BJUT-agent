param([string]$Python = 'python', [switch]$BackendOnly)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Push-Location $root
try {
    if (-not (Test-Path (Join-Path $root 'backend/tests/conftest.py'))) {
        throw 'Backend regression suite is maintained locally and is not included in the published source. See docs/TESTING.md for public checks.'
    }
    if (-not $BackendOnly -and -not (Test-Path (Join-Path $root 'services/portal-collector/tests'))) {
        throw 'Collector regression suite is maintained locally and is not included in the published source. See docs/TESTING.md for public checks.'
    }
    $temporary = Join-Path $root 'var/test-results/tmp'
    New-Item -ItemType Directory -Path $temporary -Force | Out-Null
    $previousTemp = $env:TEMP
    $previousTmp = $env:TMP
    $env:TEMP = $temporary
    $env:TMP = $temporary
    # Tests use synthetic data and mocked providers. Never load personal.local.json.
    & $Python -m pytest -c backend/pyproject.toml backend/tests -q --tb=short
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if (-not $BackendOnly) {
        & node --test services/portal-collector/tests/*.test.mjs
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        npm --prefix frontend run build
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
} finally {
    $env:TEMP = $previousTemp
    $env:TMP = $previousTmp
    Pop-Location
}
