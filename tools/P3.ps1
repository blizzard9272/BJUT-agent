param(
 [ValidateSet('start','stop','status','budget','backup','restore')][string]$Action='start',
 [ValidateSet('internal','public')][string]$Space='internal',
 [int]$Port=0,
 [string]$Target='',
 [string]$Backup='',
 [string]$Name=''
)
$ErrorActionPreference='Stop'
$projectRoot=Split-Path -Parent $PSScriptRoot
$arguments=@($Action,'--space',$Space)
if($Port){$arguments+=@('--port',[string]$Port)}
if($Target){$arguments+=@('--target',$Target)}
if($Backup){$arguments+=@('--backup',$Backup)}
if($Name){$arguments+=@('--name',$Name)}
& "$projectRoot\backend\.venv\Scripts\python.exe" "$PSScriptRoot\p3_demo.py" @arguments
exit $LASTEXITCODE
