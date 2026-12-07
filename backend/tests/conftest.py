from pathlib import Path
import sys, os
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'scripts/ops')]
os.environ['PYTHONPATH'] = str(ROOT/'backend/src') + os.pathsep + os.environ.get('PYTHONPATH', '')
(ROOT/'backend/data').mkdir(exist_ok=True)
state=ROOT/'var/test-results/unit-state'
state.mkdir(parents=True,exist_ok=True)
os.environ.setdefault('BJUT_RUNTIME_ROOT',str(state))
os.environ.setdefault('BJUT_COLLECTOR_ROOT',str(ROOT/'services/portal-collector'))
os.environ.setdefault('BJUT_PARSER_ROOT',str(ROOT/'var/tools/document-parser'))

os.environ.setdefault('BJUT_PARSER_SOURCE_ROOT',str(ROOT/'services/document-parser'))
os.environ.setdefault('BJUT_VERSION_FILE',str(ROOT/'VERSION'))


def pytest_configure(config):
    if os.environ.get('BJUT_REPAIR_ROOT'):
        import pytest
        raise pytest.UsageError('Legacy repair harness retired; refusing legacy target fallback')
