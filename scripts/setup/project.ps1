param([string]$Python,[string]$Environment,[string]$Wheel,[string]$DependencySeed,[switch]$CheckOnly)
$ErrorActionPreference='Stop'
$projectRoot=(Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
if($CheckOnly){
 if(-not $env:BJUT_PYTHON){throw 'Set installed BJUT_PYTHON'}
 & $env:BJUT_PYTHON -m pip check
 if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
 & $env:BJUT_PYTHON -c "from core.paths import Paths; from core.version import product_version; p=Paths.load(); print(product_version(p.version_file))"
 exit $LASTEXITCODE
}
if(-not $Python -or -not $Environment -or -not [IO.Path]::IsPathRooted($Environment)){throw 'Provide Python and a new absolute Environment path'}
if(Test-Path -LiteralPath $Environment){throw 'Environment already exists; refusing to modify it'}
if ($Wheel -or $DependencySeed) {
 if (-not $Wheel -or -not $DependencySeed) { throw 'Offline setup requires both Wheel and DependencySeed' }
 & $Python (Join-Path $projectRoot 'scripts/setup/install_backend.py') --python $Python --environment $Environment --wheel $Wheel --dependency-seed $DependencySeed
 exit $LASTEXITCODE
}
$wheelOutput=Join-Path $projectRoot ('var/releases/setup-'+[guid]::NewGuid().ToString('N'))
& $Python (Join-Path $projectRoot 'scripts/release/package_backend.py') --output $wheelOutput
if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
& $Python -m venv $Environment
if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
$installed=Join-Path $Environment 'Scripts/python.exe'
& $installed -m pip install -r (Join-Path $projectRoot 'backend/requirements.lock.txt')
if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
& $installed -m pip install setuptools==65.5.0 wheel==0.45.1
if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
$artifact=Get-ChildItem -LiteralPath $wheelOutput -Filter '*.whl'
if (@($artifact).Count -ne 1) { throw 'Expected one backend wheel' }
& $installed -m pip install $artifact.FullName --no-deps --no-index
exit $LASTEXITCODE
