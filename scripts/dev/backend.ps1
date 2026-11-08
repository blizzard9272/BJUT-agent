param([ValidateSet('start','stop','status')][string]$Action='status')
$ErrorActionPreference='Stop'
if(-not $env:BJUT_PYTHON -or -not (Test-Path -LiteralPath $env:BJUT_PYTHON -PathType Leaf)){throw 'Set BJUT_PYTHON to the installed backend interpreter'}
if(-not $env:BJUT_SOURCE_ROOT -or -not [IO.Path]::IsPathRooted($env:BJUT_SOURCE_ROOT)){throw 'Set an absolute configured source root'}
# The explicit deployment slot takes precedence over terminal PYTHONPATH/cwd.
& $env:BJUT_PYTHON -I -c "import os,runpy,sys;sys.path.insert(0,os.environ['BJUT_SOURCE_ROOT']);sys.argv=['core.launcher',sys.argv[1]];runpy.run_module('core.launcher',run_name='__main__')" $Action
if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
