param(
 [ValidateSet('start','stop','status','calls','backup','restore')][string]$Action='start',
 [string]$Backup='', [string]$Name='', [string]$Target='', [int]$Port=8097
)
$ErrorActionPreference='Stop'
$projectRoot=Split-Path -Parent $PSScriptRoot
$arguments=@($Action,'--port',[string]$Port)
if($Backup){$arguments+=@('--backup',$Backup)}
if($Name){$arguments+=@('--name',$Name)}
if($Target){$arguments+=@('--target',$Target)}
& "$projectRoot\backend\.venv\Scripts\python.exe" "$PSScriptRoot\ollama_local.py" @arguments
exit $LASTEXITCODE
