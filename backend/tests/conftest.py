from pathlib import Path
import sys, os
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'tools')]
state=ROOT/'backend/tests/_output/source-migration/test-state'
state.mkdir(parents=True,exist_ok=True)
os.environ.setdefault('BJUT_RUNTIME_ROOT',str(state))
os.environ.setdefault('BJUT_COLLECTOR_ROOT',str(ROOT/'services/portal-collector'))
os.environ.setdefault('BJUT_PARSER_ROOT',str(ROOT/'work/P3_Intranet/Personal/AssetRuntime'))

os.environ.setdefault('BJUT_PARSER_SOURCE_ROOT',str(ROOT/'services/document-parser'))
os.environ.setdefault('BJUT_VERSION_FILE',str(ROOT/'VERSION'))


def pytest_configure(config):
    if os.environ.get('BJUT_REPAIR_ROOT') and not config.pluginmanager.hasplugin('source_migration_repair_support'):
        import pytest
        raise pytest.UsageError('Explicit isolated repair root requires -p source_migration_repair_support; refusing legacy target fallback')
