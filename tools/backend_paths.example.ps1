# Transition example only. Dot-source an edited local copy; never overwrite private runtime files.
# Use an interpreter where `pip install -e backend --no-deps` has been completed.
$env:BJUT_PYTHON = 'D:\SoftwareProjects\BJUT-agent\backend\.venv\Scripts\python.exe'
$env:BJUT_SOURCE_ROOT = 'D:\SoftwareProjects\BJUT-agent\backend\src'
$env:BJUT_RUNTIME_ROOT = 'D:\SoftwareProjects\BJUT-agent\work\P3_Intranet\Personal'
$env:BJUT_RUNTIME_FILE = 'D:\SoftwareProjects\BJUT-agent\work\P3_Intranet\Personal\runtime\personal.json'
$env:BJUT_FRONTEND_DIST = 'D:\SoftwareProjects\BJUT-agent\frontend\dist'
$env:BJUT_COLLECTOR_ROOT = 'D:\SoftwareProjects\BJUT-agent\services\portal-collector'
$env:BJUT_PARSER_ROOT = 'D:\SoftwareProjects\BJUT-agent\work\P3_Intranet\Personal\AssetRuntime'
# Administrative tools additionally require BJUT_PROJECT_ROOT; not a business-source lookup.
$env:BJUT_PROJECT_ROOT = 'D:\SoftwareProjects\BJUT-agent'

$env:BJUT_PARSER_SOURCE_ROOT = 'D:\SoftwareProjects\BJUT-agent\services\document-parser'
$env:BJUT_VERSION_FILE = 'D:\SoftwareProjects\BJUT-agent\VERSION'
