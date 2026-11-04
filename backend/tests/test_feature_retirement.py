"""Retired writes, historical sentinels and source-version protection."""
from contextlib import closing
from pathlib import Path
import importlib.util,json
import pytest
from fastapi.testclient import TestClient
from api.application import create_app
from persistence.storage import connect,get_document
from ingestion.ingestion import DocumentInput,import_documents
from retrieval.search import build_index,search,validate_evidence,IndexUnavailable

@pytest.fixture
def target(tmp_path):
    db=tmp_path/'synthetic.sqlite3'
    import_documents([DocumentInput(title='合成资料',body='这是合成资料，编号ALIVE3199，登记费用42元。',url='https://www.bjut.edu.cn/synthetic')],db)
    with TestClient(create_app(db)):
        pass
    with closing(connect(db)) as c,c:
        c.execute("INSERT INTO faqs VALUES(9001,'历史问题','历史答案','reviewed','2026-01-01')")
        c.execute("INSERT INTO document_status_state VALUES(1,'2026-01-01',7)")
    build_index(db)
    return db

@pytest.mark.parametrize('method',['GET','POST','PUT','DELETE'])
def test_old_endpoints_fail_before_body_parsing_without_data_changes(target,method):
    def snapshot():
        with closing(connect(target)) as c:return {name:[tuple(r) for r in c.execute('SELECT * FROM '+name)] for name in ['documents','faqs','faq_sources','document_status_state','chunks']}
    before=snapshot()
    with TestClient(create_app(target)) as client:
        for endpoint in ['/api/faqs','/api/faq-management/9001','/api/document-states/1/preview','/api/document-states/previews/old/confirm']:
            assert client.request(method,endpoint,content=b'{invalid').status_code==410
    assert snapshot()==before

def test_compatibility_catalog_never_reads_faq_implementation(target):
    assert importlib.util.find_spec('documents.faqs') is None
    assert importlib.util.find_spec('documents.faq_management') is None
    with TestClient(create_app(target)) as client:
        data=client.get('/api/document-status').json()
        assert data['faqs']==[] and data['documents'][0]['status_revision']==7
        assert not any(p.startswith(('/api/faqs','/api/faq-management','/api/document-states')) for p in client.get('/openapi.json').json()['paths'])

def test_historical_disabled_values_and_status_revision_are_still_evidence_gates(target):
    old=search('ALIVE3199',target);assert old['hits']
    with closing(connect(target)) as c,c:c.execute('UPDATE documents SET enabled=0 WHERE id=1')
    with TestClient(create_app(target)) as client:
        assert client.post('/api/document-states/1/preview',json={'enabled':True}).status_code==410
    assert not get_document(target,1)['enabled']
    with pytest.raises(IndexUnavailable):validate_evidence(old,target)
    build_index(target);assert not search('ALIVE3199',target)['hits']
    with closing(connect(target)) as c:
        assert c.execute('SELECT revision FROM document_status_state').fetchone()[0]==7
        assert c.execute('SELECT answer FROM faqs').fetchone()[0]=='历史答案'


def test_package_version_gate_rejects_future_drift(tmp_path,monkeypatch):
    import importlib.util
    root=Path(__file__).resolve().parents[2]
    spec=importlib.util.spec_from_file_location('retirement_packaging',root/'scripts/release/package_backend.py')
    package=importlib.util.module_from_spec(spec);spec.loader.exec_module(package)
    assert package.check()==(root/'VERSION').read_text('utf-8').strip()
    (tmp_path/'backend').mkdir();(tmp_path/'VERSION').write_text('0.2.0',encoding='utf-8')
    (tmp_path/'backend/pyproject.toml').write_text('[project]\nversion="0.1.0"\n',encoding='utf-8')
    monkeypatch.setattr(package,'ROOT',tmp_path)
    with pytest.raises(RuntimeError,match='product_package_version_mismatch'):package.check()

def test_missing_isolation_plugin_refuses_collection_before_any_target_work(tmp_path):
    import os,subprocess,sys
    root=Path(__file__).resolve().parents[2]
    env=dict(os.environ,BJUT_REPAIR_ROOT=str(tmp_path/'not-initialized'))
    result=subprocess.run([sys.executable,'-m','pytest','backend/tests/test_feature_retirement.py','--collect-only','-q'],cwd=root,env=env,capture_output=True,timeout=30)
    assert result.returncode==4 and b'refusing legacy target fallback' in result.stderr
    assert not list(tmp_path.iterdir())
