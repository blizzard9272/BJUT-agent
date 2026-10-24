"""Real PostgreSQL contracts. Provider vectors/failures here are explicitly Mock.

Run only against a disposable imported P1 target with BJUT_P1_TEST_TARGET.
"""
import os,json,sqlite3
from pathlib import Path
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from storage import connect,get_document
from postgres_store import engine_for,runtime_database
from rag_budget import RagBudget
from retrieval import load_snapshot,search,build_index,validate_evidence,IndexUnavailable
from vector_cache import semantic_scores,read_vector,store_vector,digest,chunk_key
from embedding_client import EmbeddingSettings,EmbeddingReply,EmbeddingError
from file_import import FileImportService
from file_update import FileUpdateService
from document_status import DocumentStatusService
from faq_management import FAQService,SaveFAQ
from web_import import ImportProblem,extract_article
from web_update import UpdateService
from ingestion import import_documents
from main import create_app

TARGET=os.environ.get('BJUT_P1_TEST_TARGET')
pytestmark=pytest.mark.skipif(not TARGET,reason='Requires isolated real PostgreSQL P1 target')
ROOT=Path(__file__).resolve().parents[2]
RUN='BJUT-RAG-20261018-1'

@pytest.fixture(scope='module')
def db():return Path(TARGET).resolve()
@pytest.fixture(autouse=True)
def no_real_calls(monkeypatch,db):
    monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED','false')
    monkeypatch.setenv('BJUT_EMBEDDING_ENABLED','false')
    monkeypatch.setenv('BJUT_RAG_BUDGET_DB',str(db))
    monkeypatch.setenv('BJUT_RAG_RUN_ID',RUN)

def test_imported_relations_runtime_and_exact_cost(db):
    assert runtime_database(db)['backend']=='postgresql'
    state,documents,rows,_=load_snapshot(db)
    assert len(documents)==8 and len(rows)==231
    with engine_for(str(db)).connect() as c:
        assert c.exec_driver_sql('SELECT count(*) FROM p1_vectors').scalar_one()==276
        assert c.exec_driver_sql('SELECT count(*) FROM rag_requests').scalar_one()==367
        assert c.exec_driver_sql('SELECT SUM(CASE WHEN status=\'settled\' THEN actual_cost_numeric ELSE reserved_cost_numeric END)::text FROM rag_requests').scalar_one()==RagBudget(db,RUN).snapshot()['cost_yuan_reserved_or_actual']

def test_cached_cosine_matches_numpy_and_sqlite_evidence(db,tmp_path):
    from vector_cache import read_vector
    from postgres_vectors import cosine_scores
    import shutil
    frozen=Path(json.loads((ROOT/'work/P1_PostgreSQL/frozen-source.json').read_text())['path'])
    local=tmp_path/'bjut.sqlite3';shutil.copy2(frozen/'bjut.sqlite3',local);shutil.copytree(frozen/'uploads',tmp_path/'uploads')
    settings=EmbeddingSettings(api_key='fixture',enabled=True)
    with closing(connect(db)) as c:
        row=c.execute("SELECT * FROM embedding_cache WHERE kind='query' LIMIT 1").fetchone()
        q=np.array(json.loads(row['vector_json']));namespace=row['namespace']
    # Replay an existing real cached vector for numerical parity, no provider.
    query='我要报名2027年硕士研究生报名需要满足哪些条件？需要哪些材料？'
    for path in (db,local):
        with closing(connect(path)) as c,c:store_vector(c,namespace,'query',digest(['query',query]),q)
    client=Mock();client.settings=settings;client.embed.side_effect=AssertionError('provider forbidden')
    state,docs,rows,_=load_snapshot(db)
    from rag_consent import document_allowed
    eligible=[r for r in rows if document_allowed(db,docs[r['document_id']])]
    scores=cosine_scores(db,namespace,eligible,q,state['checksum'])
    with closing(connect(local)) as c:
        expected={r['id']:float(read_vector(c,namespace,'document',chunk_key(r),1024) @ q) for r in eligible}
    error=max(abs(scores[k]-expected[k]) for k in scores)
    assert error<1e-6
    pg=search(query,db,embedding_client=client);old=search(query,local,embedding_client=client)
    assert [h['chunk_id'] for h in pg['hits']]==[h['chunk_id'] for h in old['hits']]
    assert pg['hits']
    Path(os.environ.get('BJUT_P1_VECTOR_PARITY_EVIDENCE',ROOT/'work/P1_PostgreSQL/evidence/vector-parity.json')).write_text(json.dumps({'mode':'historical cached vector replay; no provider calls','eligible_chunks':len(eligible),'max_abs_error':error,'sqlite_top5':[h['chunk_id'] for h in old['hits']],'postgres_top5':[h['chunk_id'] for h in pg['hits']]},indent=2),encoding='utf-8')
    client.embed.assert_not_called()

def test_foreign_key_unique_and_rollback(db):
    engine=engine_for(str(db))
    with pytest.raises(Exception):
        with engine.begin() as c:c.exec_driver_sql("INSERT INTO chunks(document_id,body) VALUES(999999999,'invalid')")
    before=get_document(db,1)
    with pytest.raises(RuntimeError):
        with closing(connect(db)) as c,c:
            c.execute('BEGIN IMMEDIATE');c.execute("UPDATE documents SET title='rollback probe' WHERE id=1")
            raise RuntimeError('injected')
    assert get_document(db,1)==before
    with pytest.raises(Exception):
        with engine.begin() as c:
            c.exec_driver_sql('INSERT INTO documents(title,body,source_kind,url,collected_at,content_fingerprint) SELECT title,body,source_kind,url,collected_at,content_fingerprint FROM documents WHERE id=1')

def test_pgvector_sql_failure_degrades_to_valid_bm25(db):
    engine=engine_for(str(db));client=Mock();client.settings=EmbeddingSettings(api_key='fixture',enabled=True)
    client.embed.side_effect=AssertionError('provider forbidden')
    with engine.begin() as c:c.exec_driver_sql('ALTER TABLE p1_vectors RENAME TO p1_vectors_failure_probe')
    try:
        r=search('我要报名2027年硕士研究生报名需要满足哪些条件？需要哪些材料？',db,embedding_client=client)
        assert r['hits'] and r['retrieval_mode']=='bm25' and r['embedding_status']=='embedding_storage_unavailable'
        client.embed.assert_not_called()
    finally:
        with engine.begin() as c:c.exec_driver_sql('ALTER TABLE p1_vectors_failure_probe RENAME TO p1_vectors')

def test_upload_three_formats_originals_pdf_page_and_cancellation(db):
    files=FileImportService(db)
    rawpdf=(ROOT/'backend/tests/fixtures/pdf/中文分页核验-20240101.pdf').read_bytes()
    samples=[('P1隔离验收.txt','紫藤事务核验资料。仅为数据库迁移测试，不是学校政策。'.encode()),('P1隔离验收.md','# 银杏事务核验\n\n银杏事务核验编号为P1。'.encode()),('P1隔离验收.pdf',rawpdf)]
    with TestClient(create_app(db)) as client:
        before=len(client.get('/api/documents').json())
        p=files.preview('取消.txt',b'cancel probe');files.cancel(p['preview_id'])
        with pytest.raises(ImportProblem):files.confirm(p['preview_id'])
        assert len(client.get('/api/documents').json())==before
        for name,raw in samples:
            preview=files.preview(name,raw);reply=files.confirm(preview['preview_id']);did=reply['document_id']
            assert did>8
            assert files.confirm(preview['preview_id'])==reply
            assert reply['index_status']=='ready'
            assert client.get(f'/api/documents/{did}/original').content==raw
            if name.endswith('.pdf'):
                from pypdf import PdfReader
                from io import BytesIO
                projection=client.get(f'/api/documents/{did}/pages/3')
                assert projection.status_code==200 and len(PdfReader(BytesIO(projection.content)).pages)==1

def test_concurrent_preview_confirm_aba_and_no_reapproval(db):
    service=DocumentStatusService(db);before=get_document(db,7)
    p=service.preview(7,False)
    services=[DocumentStatusService(db),DocumentStatusService(db)]
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda s:s.confirm(p['preview_id']),services))
    # The second concurrent confirmation may see the committed pending receipt
    # while the first request is rebuilding. The status transition is once.
    assert all(r['status']=='disabled' and not r['enabled'] for r in results)
    assert not get_document(db,7)['enabled']
    assert service.info(7)['last_result']['bm25_status']=='ready'
    restore=service.preview(7,True);service.confirm(restore['preview_id'])
    assert get_document(db,7)==before
    with pytest.raises(ImportProblem):service.confirm(p['preview_id'])
    with closing(connect(db)) as c:
        assert c.execute('SELECT revision FROM document_status_state WHERE document_id=7').fetchone()[0]==2

def test_cross_format_replace_stale_preview_and_receipt(db):
    service=FileUpdateService(db);before=get_document(db,8)
    stale=service.preview(8,'P1替换.md','松柏版本核验。'.encode())['preview']
    current=service.preview(8,'P1替换.txt','松柏版本核验更新。'.encode())['preview']
    result=service.confirm(current['preview_id'])
    assert result['bm25_status']=='ready' and get_document(db,8)['id']==before['id']
    assert get_document(db,8)['pages_json'] is None
    assert FileUpdateService(db).confirm(current['preview_id'])==result
    with pytest.raises(ImportProblem):service.confirm(stale['preview_id'])

def test_website_update_faq_trigger_and_transaction_recovery(db):
    url='https://www.bjut.edu.cn/info/1001/p1-isolated.htm'
    def html(place):return (f'<meta charset="utf-8"><meta name="ArticleTitle" content="P1隔离网页事务探针"><article><p>紫藤事务核验地址为{place}，仅为模拟更新。</p><p>'+('学生应根据模拟通知核对课程与对象条件，本记录只用于隔离数据库事务验证。'*3)+'</p></article>').encode()
    doc=extract_article(html('东楼'),url)[0];did=import_documents([doc],db)[0]['id'];build_index(db)
    with closing(connect(db)) as c,c:
        fid=c.execute("INSERT INTO faqs(question,answer,review_status,reviewed_at) VALUES('P1隔离FAQ','模拟答案','reviewed','2026-10-19')").lastrowid
        c.execute('INSERT INTO faq_sources VALUES(?,?,?,?)',(fid,did,doc.fingerprint(),'紫藤事务核验地址为东楼，仅为模拟更新。'))
    fetcher=Mock();fetcher.read.return_value=(url,html('西楼'))
    service=UpdateService(db,fetcher=fetcher)
    preview=service.check(did)['preview'];result=service.confirm(preview['preview_id'])
    assert result['bm25_status']=='ready'
    with closing(connect(db)) as c:
        assert c.execute('SELECT review_status FROM faqs WHERE id=?',(fid,)).fetchone()[0]=='pending'
        assert c.execute('SELECT revision FROM faq_versions WHERE faq_id=?',(fid,)).fetchone()[0]>=2
    assert UpdateService(db).confirm(preview['preview_id'])==result
    assert '西楼' in get_document(db,did)['body']

def test_injected_faq_failure_rolls_back_status_content_and_receipt(db):
    service=DocumentStatusService(db);before=get_document(db,1);preview=service.preview(1,False)
    engine=engine_for(str(db))
    with engine.begin() as c:
        c.exec_driver_sql("CREATE FUNCTION p1_fail_probe() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'isolated injected failure'; END $$")
        c.exec_driver_sql('CREATE TRIGGER p1_fail_probe BEFORE UPDATE ON faqs FOR EACH ROW EXECUTE FUNCTION p1_fail_probe()')
    try:
        with pytest.raises(ImportProblem):service.confirm(preview['preview_id'])
        assert get_document(db,1)==before
        with closing(connect(db)) as c:
            assert c.execute('SELECT confirmed_at FROM document_status_previews WHERE preview_id=?',(preview['preview_id'],)).fetchone()[0] is None
    finally:
        with engine.begin() as c:
            c.exec_driver_sql('DROP TRIGGER p1_fail_probe ON faqs');c.exec_driver_sql('DROP FUNCTION p1_fail_probe()')

def test_ledger_concurrency_uncertain_and_restart_continuity(db):
    budget=RagBudget(db,RUN);before=budget.snapshot()
    def record(i):
        b=RagBudget(db,RUN);key=b.reserve('model','P1-MOCK-accounting',payload_bytes=0)
        b.settle(key,input_tokens=0,output_tokens=0) if i%2 else b.uncertain(key)
        return key
    with ThreadPoolExecutor(4) as pool:keys=list(pool.map(record,range(8)))
    assert len(set(keys))==8
    after=RagBudget(db,RUN).snapshot()
    assert after['model_requests']==before['model_requests']+8 and not after['limits_enforced']

def test_runtime_api_download_traversal_and_failure_contract(db):
    with TestClient(create_app(db)) as client:
        assert client.get('/api/runtime').json()['storage']['database']==runtime_database(db)['database']
        assert client.get('/api/documents/7/original?path=../bjut.sqlite3').status_code==400
        assert client.get('/api/documents/9999999').status_code==404
        assert client.get('/api/faqs').status_code==200
        assert client.get('/api/document-status').status_code==200
