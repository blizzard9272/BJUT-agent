param([Parameter(Mandatory=$true)][string]$IdentityFile, [switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$saved = Get-Content -LiteralPath $IdentityFile -Raw -Encoding UTF8 | ConvertFrom-Json
$identities = @($saved.processes | ForEach-Object { $_ })
if ($identities.Count -eq 0) { throw 'No owned process identities recorded; refusing to stop.' }
# Check every live identity before stopping any process.
foreach ($entry in $identities) {
    $current = Get-CimInstance Win32_Process -Filter "ProcessId = $($entry.ProcessId)"
    if ($null -eq $current) { continue }
    if ($current.CreationDate.ToUniversalTime().Ticks.ToString() -ne [string]$entry.CreatedTicks -or
        $current.CommandLine -cne $entry.CommandLine -or $current.ExecutablePath -cne $entry.ExecutablePath) {
        throw "PID identity mismatch: $($entry.ProcessId). No process was stopped."
    }
}
if ($CheckOnly) { Write-Output 'Owned process identities verified.'; exit 0 }
foreach ($entry in $identities) {
    $current = Get-CimInstance Win32_Process -Filter "ProcessId = $($entry.ProcessId)"
    if ($null -eq $current) { continue }
    if ($current.CreationDate.ToUniversalTime().Ticks.ToString() -ne [string]$entry.CreatedTicks -or
        $current.CommandLine -cne $entry.CommandLine -or $current.ExecutablePath -cne $entry.ExecutablePath) {
        throw "PID identity changed before stop: $($entry.ProcessId)"
    }
    Stop-Process -Id $entry.ProcessId -ErrorAction Stop
}
Write-Output 'Owned demo processes stopped.'
