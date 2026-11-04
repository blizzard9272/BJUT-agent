"""Migration gates for canonical services and explicit deployment boundaries."""
import importlib.util,json
from pathlib import Path
import pytest
from core.paths import collector_ports,parser_source_root
from core.version import product_version
from parsing import asset_parser
ROOT=Path(__file__).resolve().parents[2]

def test_single_worker_is_external_to_backend(monkeypatch):
    monkeypatch.setenv('BJUT_PARSER_SOURCE_ROOT',str(ROOT/'services/document-parser'))
    assert asset_parser.worker_path()==ROOT/'services/document-parser/src/worker.py'
    assert Path(asset_parser.Parser.__module__ and asset_parser._implementation(str(asset_parser.worker_path())).__file__)==asset_parser.worker_path()
    assert 'class Parser' not in (ROOT/'backend/src/parsing/asset_parser.py').read_text('utf-8')

def test_parser_source_missing_fails_closed(monkeypatch):
    monkeypatch.delenv('BJUT_PARSER_SOURCE_ROOT',raising=False)
    with pytest.raises(RuntimeError,match='missing_absolute_path'):parser_source_root()

@pytest.mark.parametrize('api,proxy',[('55563','55563'),('80','55564'),('bad','55564')])
def test_collector_invalid_ports_rejected(monkeypatch,api,proxy):
    monkeypatch.setenv('BJUT_COLLECTOR_PORT',api);monkeypatch.setenv('BJUT_PROXY_PORT',proxy)
    with pytest.raises(RuntimeError,match='collector_ports_invalid'):collector_ports()

def test_product_version_has_one_source(tmp_path):
    assert product_version(ROOT/'VERSION')==json.loads((ROOT/'frontend/dist/build-info.json').read_text('utf-8'))['version']

def test_product_version_mismatch_rejected(tmp_path):
    file=tmp_path/'VERSION';file.write_text('999.0.0',encoding='utf-8')
    with pytest.raises(RuntimeError):product_version(file)

def test_formal_services_no_old_source_dependency():
    for root in [ROOT/'services/portal-collector/src',ROOT/'services/document-parser/src']:
        for file in root.rglob('*'):
            if file.suffix in {'.mjs','.py'}:
                text=file.read_text('utf-8')
                assert 'Personal/app' not in text and 'Personal/portal' not in text
    assert not list((ROOT/'work/P3_Intranet/Personal/frontend/src').rglob('*.vue'))
