param([switch]$CheckOnly)
$ErrorActionPreference='Stop'
if(-not $env:BJUT_PARSER_ROOT -or -not $env:BJUT_PARSER_SOURCE_ROOT){throw 'Set explicit parser installation and source roots'}
$parserPython=Join-Path $env:BJUT_PARSER_ROOT '.venv/Scripts/python.exe'
if(-not $CheckOnly){
 if(Test-Path -LiteralPath $env:BJUT_PARSER_ROOT){throw 'Parser installation root exists; refusing to reinstall or upgrade it'}
 if(-not $env:BJUT_PYTHON){throw 'Set BJUT_PYTHON'}
 & $env:BJUT_PYTHON -m venv (Join-Path $env:BJUT_PARSER_ROOT '.venv')
 if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
 & $parserPython -m pip install -r (Join-Path $env:BJUT_PARSER_SOURCE_ROOT 'requirements.lock.txt')
 if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
}
if(-not(Test-Path -LiteralPath $parserPython -PathType Leaf)){throw 'Parser interpreter missing'}
& $parserPython -m pip check
if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
& $parserPython -c "import PIL,docx,openpyxl,xlrd,pypdf,pdfplumber,pypdfium2; print('Parser dependencies available; OCR uses the backend cloud adapter')"
exit $LASTEXITCODE
