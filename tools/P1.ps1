param(
 [ValidateSet('start','stop','status','budget','db-stop','backup','restore','cutover')][string]$Action='start',
 [string]$Target='',
 [int]$Port=8092,
 [string]$Backup='',
 [string]$Name=''
)
$ErrorActionPreference='Stop'
$projectRoot=Split-Path -Parent $PSScriptRoot
$arguments=@($Action,'--port',[string]$Port)
if($Target){$arguments+=@('--target',$Target)}
if($Backup){$arguments+=@('--backup',$Backup)}
if($Name){$arguments+=@('--name',$Name)}
& "$projectRoot\backend\.venv\Scripts\python.exe" "$PSScriptRoot\p1_demo.py" @arguments
exit $LASTEXITCODE
