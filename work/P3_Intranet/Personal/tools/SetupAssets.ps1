param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..\..')).Path
$basePython = Join-Path $projectRoot 'backend\.venv\Scripts\python.exe'
$assetRoot = Join-Path $PSScriptRoot '..\AssetRuntime'
$assetPython = Join-Path $assetRoot '.venv\Scripts\python.exe'
$lockFile = Join-Path $assetRoot 'requirements.lock.txt'
if (-not $CheckOnly) {
    if (-not (Test-Path -LiteralPath $assetPython)) {
        & $basePython -m venv (Join-Path $assetRoot '.venv')
        if ($LASTEXITCODE -ne 0) { throw 'Asset environment creation failed.' }
    }
    & $assetPython -m pip --disable-pip-version-check install --requirement $lockFile
    if ($LASTEXITCODE -ne 0) { throw 'Asset dependencies installation failed.' }
}
if (-not (Test-Path -LiteralPath $assetPython)) { throw 'Asset environment is missing; run without -CheckOnly to install.' }
& $assetPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Asset dependency check failed.' }
& $assetPython -c "import PIL, docx, openpyxl, xlrd, pypdf, pdfplumber, pypdfium2, rapidocr_onnxruntime; print('Asset parser imports verified.')"
if ($LASTEXITCODE -ne 0) { throw 'Asset parser imports failed.' }
Write-Output 'Python parser environment ready. Legacy DOC additionally requires the documented WSL office setup.'
