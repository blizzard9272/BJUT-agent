"""Real isolated-PG issue/recovery tests plus no-network historical scope checks."""
from datetime import date
import json
import os
from pathlib import Path
import sys
import threading
import time
from uuid import uuid4

import pytest

HOME=Path(__file__).resolve().parents[1]
from persistence.processing_store import ProcessingStore, classification, upgrade
from ingestion.processing_service import ProcessingManager
from ingestion.p33_service import PersonalService


@pytest.mark.parametrize('reason,stage,allowed',[
    ('navigation_timeout','read',True),('unverified_destination_blocked','read',False),
    ('destination_scope_denied','read',False),('browser_disconnected','enumeration',False),
    ('notice_save_failed','store',True),('keyword_index_failed','keyword',True),
    ('local_embedding_unavailable','vector',True),('source_not_observed','source',False),
    ('unknown_code','enumeration',False)])
def test_classification_is_fail_closed(reason,stage,allowed):
    assert bool(classification(reason,stage)['action'])==allowed


@pytest.fixture
def manager(tmp_path):
    target=os.environ.get('P33_PROCESSING_TEST_TARGET')
    if not target:pytest.skip('Explicit isolated personal restore required')
    from persistence.postgres_store import engine_for
    with engine_for(target).connect() as c:
        assert c.exec_driver_sql('SELECT current_database()').scalar().startswith('bjut_p1_issues_')
    upgrade(Path(target))
    service=PersonalService(tmp_path,Path(target))
    manager=ProcessingManager(service);service.processing=manager
    return manager


def record(manager,stage='keyword',**kw):
    return manager.repo.record(stage=stage,reason='synthetic_failure',source=uuid4().hex,title='合成隔离异常',**kw)


def wait(manager,key):
    deadline=time.monotonic()+20
    while manager.service.active_run() and time.monotonic()<deadline:time.sleep(.02)
    assert manager.service.active_run() is None
    return manager.repo.request(key)


def test_upgrade_additive_and_snapshot_digest(manager):
    from persistence.postgres_store import engine_for
    from hashlib import sha256
    def manifest():
        with engine_for(str(manager.service.target)).connect() as c:
            tables=c.exec_driver_sql("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename").scalars().all()
            result={}
            for table in tables:
                quoted=table.replace('"','""')
                rows=c.exec_driver_sql('SELECT * FROM "'+quoted+'"').all()
                raw=sorted(json.dumps(list(row),default=str,sort_keys=True) for row in rows)
                result[table]=sha256('\n'.join(raw).encode()).hexdigest()
            return result
    before=manifest();upgrade(manager.service.target)
    assert manifest()==before
    digest=manager.repo.snapshot({'title':'合成','body':'isolated content'})
    assert manager.repo.load_snapshot(digest)['body']=='isolated content'
    p=manager.service.home/'private'/'processing-snapshots'/(digest+'.json')
    p.write_text('{}')
    with pytest.raises(ValueError,match='snapshot_changed'):manager.repo.load_snapshot(digest)
    with pytest.raises(ValueError):manager.repo.load_snapshot('../escape')


def test_revision_claim_idempotency_and_history(manager):
    key=record(manager);row=manager.repo.get(key);request=uuid4().hex
    with pytest.raises(ValueError,match='changed'):manager.repo.claim(key,row['revision']+1,request)
    assert manager.repo.claim(key,row['revision'],request)
    assert not manager.repo.claim(key,row['revision'],request)
    manager.repo.finish(key,request,success=True,result={'verified':True})
    assert manager.repo.get(key)['state']=='resolved'
    assert len(manager.repo.attempts(key))==2
    assert manager.repo.request(request)['status']=='complete'
    observed=next(r['request_id'] for r in manager.repo.attempts(key) if r['action']=='observed')
    with pytest.raises(ValueError,match='conflict'):manager.start_recovery(key,row['revision'],observed)


def test_database_failure_keeps_local_metadata_envelope(manager,monkeypatch):
    monkeypatch.setattr(manager.repo,'record',lambda **_kw:(_ for _ in ()).throw(RuntimeError('synthetic PG unavailable')))
    key=manager.record_event(stage='store',reason='notice_save_failed',source='synthetic-envelope',
        title='合成数据库故障',payload={'snapshot':'a'*64})
    stored=manager.service.home/'private'/'processing-pending'/(key+'.json')
    assert stored.exists()
    projected=next(r for r in manager.all_rows() if r['id']==key)
    assert projected['revision']==0 and projected['payload']['snapshot']=='a'*64


def test_atomic_notice_compare_and_swap_preserves_newer_body(manager):
    from persistence import portal_store
    from persistence.storage import get_document
    notice={'title':'合成原子版本'+uuid4().hex,'body':'合成原始正文，报名需要提交登记表。'*12,
        'category':'校发通知','url':'https://my.bjut.edu.cn/notice/synthetic-'+uuid4().hex,
        'first_published_at':'2026-10-12','latest_published_at':'2026-10-12'}
    portal_store.upsert_notice(manager.service.target,notice,uuid4().hex)
    row=portal_store.notice_for_url(manager.service.target,notice['url'])
    fingerprint=get_document(manager.service.target,row['document_id'])['content_fingerprint']
    newer={**notice,'body':notice['body']+'并发版本的额外要求。'}
    portal_store.upsert_notice(manager.service.target,newer,uuid4().hex)
    with pytest.raises(ValueError,match='source_changed'):
        portal_store.upsert_notice(manager.service.target,notice,uuid4().hex,expected_fingerprint=fingerprint)
    with pytest.raises(ValueError,match='source_changed'):
        portal_store.upsert_notice(manager.service.target,notice,uuid4().hex,expected_absent=True)
    assert get_document(manager.service.target,row['document_id'])['body']==newer['body']


def test_interrupted_attempt_stays_uncertain_and_explicit(manager):
    key=record(manager);request=uuid4().hex
    manager.repo.claim(key,manager.repo.get(key)['revision'],request)
    manager.repo.recover_interrupted()
    assert manager.repo.get(key)['state']=='pending'
    assert manager.repo.request(request)['status']=='uncertain'
    assert manager.repo.request(request)['result']['retry_requires_explicit_action']


def test_gap_projection_never_grants_permission(manager):
    journal=manager.service.sync_journal
    journal.record_gap('校发通知',{'url':'https://my.bjut.edu.cn/list','entry_title_sha256':'a'*64},
                       'unverified_destination_blocked')
    row=next(r for r in manager.all_rows() if r['reason']=='unverified_destination_blocked')
    assert row['revision']==0 and manager.detail(row['id'])['verification_required']
    with pytest.raises(ValueError,match='verification_required'):manager.start_recovery(row['id'],0,uuid4().hex)
    assert not journal.read()['gaps'][row['payload']['gap_id']]['restriction_confirmed']


def test_parallel_recovery_rejected_and_lost_response_reuses(manager,monkeypatch):
    key=record(manager);row=manager.repo.get(key);request=uuid4().hex;gate=threading.Event()
    def recover(row,request,cancel):
        gate.wait(5)
        manager.repo.finish(row['id'],request,success=True,result={'verified':True})
        with manager.service._guard:manager.service._active=None
    monkeypatch.setattr(manager,'_recover',recover)
    first=manager.start_recovery(key,row['revision'],request)
    assert first['status']=='running'
    assert manager.start_recovery(key,row['revision'],request)['reused']
    second=record(manager)
    with pytest.raises(ValueError,match='already_running'):
        manager.start_recovery(second,manager.repo.get(second)['revision'],uuid4().hex)
    gate.set();wait(manager,request)
    assert manager.start_recovery(key,row['revision'],request)['reused']


def test_real_store_failure_snapshot_recovery_and_keyword_probe(manager,monkeypatch):
    from persistence import portal_store
    from retrieval import search as retrieval
    private=manager.service.home/'private';private.mkdir(exist_ok=True)
    (private/'approved-origins.json').write_text(json.dumps({'version':2,'destinations':[
        {'host':'my.bjut.edu.cn','protocol':'https','port':443,'addresses':['192.0.2.1'],'destination_id':'synthetic'}]}))
    notice={'title':'合成隔离历史通知'+uuid4().hex,'body':'合成隔离通知的报名日期为十月十二日，请提交测试登记材料。'*10,
        'category':'校发通知','url':'https://my.bjut.edu.cn/notice/synthetic-'+uuid4().hex,
        'first_published_at':'2026-10-12','latest_published_at':'2026-10-12'}
    original=portal_store.upsert_notice
    monkeypatch.setattr(portal_store,'upsert_notice',lambda *_:(_ for _ in ()).throw(RuntimeError('synthetic store failure')))
    with pytest.raises(RuntimeError):manager.save_notice(notice,uuid4().hex,'backfill')
    row=next(r for r in manager.all_rows() if r['title']==notice['title'])
    monkeypatch.setattr(portal_store,'upsert_notice',original)
    monkeypatch.setattr(retrieval,'prepare_embeddings',lambda *_args,**_kwargs:{'status':'disabled'})
    def index(*_args,**_kwargs):
        retrieval.build_index(manager.service.target)
        return {'keyword':'ready','vector':'degraded'}
    monkeypatch.setattr(manager,'index',index)
    request=uuid4().hex
    manager.start_recovery(row['id'],row['revision'],request)
    receipt=wait(manager,request)
    assert receipt['status']=='complete',receipt
    assert receipt['result']['saved'] and receipt['result']['keyword_probe']=='current_version_matched'
    document=portal_store.notice_for_url(manager.service.target,notice['url'])
    assert portal_store.get_notice(manager.service.target,document['document_id'])['body']==notice['body']
    assert manager.repo.get(row['id'])['state']=='resolved'
    assert manager.start_recovery(row['id'],row['revision'],request)['reused']


def test_changed_source_refuses_old_recovery(manager):
    from persistence.storage import get_document
    from agent.rag_state import connect
    with connect(manager.service.target) as c:
        document=c.execute('SELECT id FROM documents ORDER BY id LIMIT 1').fetchone()['id']
    key=record(manager,stage='vector',document_id=document,fingerprint='0'*64)
    with pytest.raises(ValueError,match='source_changed'):
        manager.start_recovery(key,manager.repo.get(key)['revision'],uuid4().hex)


def test_historical_task_keeps_regular_progress_and_watermark(manager,monkeypatch):
    service=manager.service
    from ingestion.portal_categories import PORTAL_CATEGORIES
    service.sync_journal.save({'version':1,'baseline':{'date_from':'2026-10-16','date_to':'2026-10-22'},
        'successful_watermark':'2026-10-22','gaps':{},'receipts':{}})
    normal={'version':1,'run_id':'a'*32,'campaign_kind':'incremental','sweep_complete':True}
    service._write_time_state(normal)
    original=(service.home/'private'/'time-sync-progress.json').read_bytes()
    journal=service.sync_journal.path.read_bytes()
    calls=[]
    class Collector:
        def call(self,action,scope,**_kw):
            assert action=='capture';calls.append(scope)
            assert scope['dateFrom']=='2026-10-10' and scope['dateTo']=='2026-10-15'
            return {'categories':[{'category':scope['categories'][0],'complete':True,'list_complete':True,
                'pages':1,'item_count':0}],'notices':[],'failures':[],'request_count':1}
    service.client=Collector()
    monkeypatch.setattr(manager,'index',lambda *_args,**_kwargs:{'keyword':'ready','vector':'ready'})
    start=service.start_backfill(date(2026,10,10),date(2026,10,15))
    deadline=time.monotonic()+15
    while service.active_run() and time.monotonic()<deadline:time.sleep(.02)
    assert service.active_run() is None
    assert set(c['categories'][0] for c in calls)==set(PORTAL_CATEGORIES)
    assert service._read_time_state('backfill')['sweep_complete']
    assert (service.home/'private'/'time-sync-progress.json').read_bytes()==original
    assert service.sync_journal.path.read_bytes()==journal
    replay=service.resume_time_sync(service._read_time_state('backfill')['run_id'])
    assert replay['reused'] and len(calls)==8


def test_backfill_invalid_and_corrupt_checkpoint_do_not_overwrite(manager):
    service=manager.service
    with pytest.raises(ValueError):service.start_backfill(date(2026,10,15),date(2026,10,10))
    with pytest.raises(ValueError):service.start_backfill(date(2026,8,1),date(2026,10,15))
    p=service.home/'private'/'backfill-time-sync-progress.json';p.parent.mkdir(exist_ok=True);p.write_text('{broken')
    with pytest.raises(ValueError,match='corrupt'):service.start_backfill(date(2026,10,10),date(2026,10,15))
    assert p.read_text()=='{broken'


def test_http_strict_model_and_projected_details(manager):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.p33_api import make_router
    app=FastAPI();app.include_router(make_router(manager.service,manager.service.target))
    with TestClient(app) as client:
        assert client.get('/api/p33/processing-issues?group=ingestion').status_code==200
        assert client.post('/api/p33/sync/backfill',json={'date_from':'2026-10-10','date_to':'2026-10-15','override':True}).status_code==422
        assert client.post('/api/p33/processing-issues/'+'a'*64+'/recover',json={'expected_revision':True,'request_id':uuid4().hex}).status_code==422
        assert client.get('/api/p33/processing-issues/'+'b'*64).status_code==404


def test_real_application_keeps_scope_guard_and_accepts_batch_filter(manager):
    from api.application import create_app
    from fastapi.testclient import TestClient
    from api.p33_api import make_router
    app=create_app(manager.service.target)
    app.include_router(make_router(manager.service,manager.service.target))
    with TestClient(app) as client:
        response=client.get('/api/p33/processing-issues?group=collection&batch=backfill')
        assert response.status_code==200
        assert client.get('/api/p33/processing-issues?scope=backfill').status_code==403
