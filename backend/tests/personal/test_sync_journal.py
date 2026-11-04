"""Synthetic only: no portal, database, model or school-body writes."""
import json
from datetime import date, datetime, timezone
from pathlib import Path
import sys
import pytest

HOME=Path(__file__).resolve().parents[1]
from ingestion.p33_service import PersonalService, _write_private_json, TZ
from ingestion.sync_journal import SyncJournal, restriction_confirmed
from ingestion.portal_categories import PORTAL_CATEGORIES
from .test_time_sync import _MemoryStore

HASH='a'*64
OTHER='b'*64

def baseline():
    return {'version':1,'campaign_kind':'initial','campaign_complete':False,'run_id':'legacy',
        'date_from':'2026-10-16','date_to':'2026-10-22','pending_receipt':None,
        'categories':{name:{'complete':name!='院部处工作信息','enumeration_complete':True,
            'reason':'unverified_destination_blocked' if name=='院部处工作信息' else None,
            'failed_reads':[{'url':'https://my.bjut.edu.cn/synthetic/list','page_number':1,
                'offset':3,'entry_title_sha256':HASH}] if name=='院部处工作信息' else []}
            for name in PORTAL_CATEGORIES}}

def test_legacy_baseline_gaps_are_durable_without_faking_body_complete(tmp_path):
    journal=SyncJournal(tmp_path,_write_private_json)
    journal.import_baseline(baseline())
    public=journal.public()
    assert public['incremental_ready'] and public['range_enumerated']
    assert not public['body_coverage_complete'] and public['gap_count']==1
    gap=public['gaps'][0]
    assert gap['state']=='unconfirmed_block' and not gap['restriction_confirmed']
    assert not gap['automatic_retry'] and not gap['permanently_ignored']
    assert journal.skipped('院部处工作信息')==[HASH]
    assert 'url' not in json.dumps(public) and 'cursor' not in json.dumps(public)
    assert SyncJournal(tmp_path,_write_private_json).public()==public
    assert journal.archive.exists()

def test_browser_block_code_is_not_a_restriction_proof(tmp_path):
    assert not restriction_confirmed({'browser_error_code':'ERR_BLOCKED_BY_CLIENT'},HASH)
    proof={'entry_title_sha256':HASH,'decision':'deny','reason':'destination_scope_denied',
           'policy_sha256':'c'*64,'destination_sha256':'d'*64}
    assert restriction_confirmed(proof,HASH)
    assert not restriction_confirmed(proof,OTHER)
    journal=SyncJournal(tmp_path,_write_private_json)
    assert journal.record_gap('校发通知',{'entry_title_sha256':HASH,'restriction_evidence':proof},
                              'unverified_destination_blocked')
    gap=journal.public()['gaps'][0]
    assert gap['restriction_confirmed'] and not gap['automatic_retry']
    with pytest.raises(ValueError,match='sync_gap_restricted'):
        journal.request_retry(gap['gap_id'])

def test_transient_failures_have_finite_recovery_and_explicit_single_retry(tmp_path):
    journal=SyncJournal(tmp_path,_write_private_json)
    for attempt in range(2):
        journal.record_gap('会议通知',{'entry_title_sha256':OTHER},'destination_connect_failed')
        gap=journal.public()['gaps'][0]
        assert gap['automatic_attempts']==attempt+1
        assert gap['automatic_retry']==(attempt==0)
    assert not gap['permanently_ignored']
    assert journal.request_retry(gap['gap_id'])['maximum_attempts']==1
    journal.record_gap('会议通知',{'entry_title_sha256':OTHER},'destination_connect_failed')
    assert not journal.public()['gaps'][0]['automatic_retry']
    journal.resolve('会议通知',OTHER)
    assert journal.public()['gap_count']==0
    assert journal.read()['gaps'][gap['gap_id']]['state']=='resolved'

def test_replayed_failure_receipt_does_not_consume_another_retry(tmp_path):
    journal=SyncJournal(tmp_path,_write_private_json)
    for _ in range(2):
        journal.record_gap('校发通知',{'entry_title_sha256':HASH},'destination_connect_failed',event_id='one-receipt')
    assert journal.public()['gaps'][0]['automatic_attempts']==1

def test_unknown_identity_cannot_establish_a_ready_baseline(tmp_path):
    state=baseline()
    state['categories']['院部处工作信息']['failed_reads'][0].pop('entry_title_sha256')
    journal=SyncJournal(tmp_path,_write_private_json)
    with pytest.raises(ValueError,match='sync_gap_identity_unavailable'):
        journal.import_baseline(state)
    assert not journal.public()['incremental_ready']

@pytest.fixture
def service_fixture(tmp_path,monkeypatch):
    memory=_MemoryStore()
    monkeypatch.setattr('ingestion.p33_service.store.sync_campaign',lambda _:dict(memory.memory['campaign']))
    def campaign(_,**values):
        for source,destination in [('initial_from','initial_sync_from'),('initial_to','initial_sync_to'),
            ('initial_complete','initial_sync_complete'),('incremental_on','last_incremental_on')]:
            if values.get(source) is not None: memory.memory['campaign'][destination]=values[source]
    monkeypatch.setattr('ingestion.p33_service.store.set_sync_campaign',campaign)
    monkeypatch.setattr('ingestion.p33_service.store.get_settings',lambda _:memory.settings())
    monkeypatch.setattr('ingestion.p33_service.store.start_run',lambda _,*args:memory.start_run(*args))
    monkeypatch.setattr('ingestion.p33_service.store.get_run',lambda _,run:memory.get_run(run))
    monkeypatch.setattr('ingestion.p33_service.store.finish_run',lambda _,*args:memory.finish_run(*args))
    monkeypatch.setattr('ingestion.p33_service.store.update_run_progress',lambda _,*args:memory.update_progress(*args))
    monkeypatch.setattr('ingestion.p33_service.store.update_category_status',lambda *_:None)
    monkeypatch.setattr('ingestion.p33_service.store.upsert_notice',lambda _,notice,run:memory.upsert(notice,run))
    monkeypatch.setattr('ingestion.p33_service.store.notice_for_url',lambda _,url:None if url not in memory.memory['docs'] else
                        {'source_key':'c'*32,**memory.memory['docs'][url]})
    monkeypatch.setattr('ingestion.p33_service.validate_portal_url',lambda url,_:url)
    monkeypatch.setattr(PersonalService,'ensure_index',lambda _: {'status':'ready'})
    builds=[]
    monkeypatch.setattr('retrieval.search.build_index',lambda _:builds.append('build'))
    service=PersonalService(tmp_path/'personal',tmp_path/'target')
    service._write_time_state(baseline())
    return service,memory,builds

def wait(service,memory,run):
    import time
    until=time.monotonic()+5
    while service.active_run() and time.monotonic()<until:time.sleep(.01)
    assert not service.active_run()
    return memory.get_run(run['run_id'])

class Portal:
    def __init__(self):self.calls=[];self.body='Synthetic unchanged body';self.fail=False
    def call(self,action,payload,**_):
        self.calls.append(payload)
        category=payload['categories'][0]
        if self.fail and category=='会议通知':
            self.fail=False
            return {'categories':[{'category':category,'pages':0,'item_count':0,'complete':False,
                'reason':'list_structure_unrecognized'}],'notices':[],'failures':[],'request_count':1}
        notices=[{'url':'https://my.bjut.edu.cn/synthetic/notice','title':'Synthetic school notice',
            'body':self.body,'category':category,'in_scope':False,'overlap_verification':True,
            'attachments':[],'entry_title_sha256':OTHER}] if category=='校发通知' else []
        return {'categories':[{'category':category,'pages':1,'item_count':len(notices),
            'complete':True,'deferred_entries':int(category=='院部处工作信息')}],
            'notices':notices,'failures':[],'request_count':1}

def test_partial_baseline_two_sweeps_update_identity_and_restart_receipt(service_fixture, monkeypatch):
    class AtBaseline(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026,10,22,12,tzinfo=TZ).astimezone(tz or timezone.utc)
    monkeypatch.setattr('ingestion.p33_service.datetime', AtBaseline)
    service,memory,builds=service_fixture
    portal=Portal();service.client=portal
    service.normal_sync_state()
    # Real PostgreSQL DATE values must not enter the JSON checkpoint as date objects.
    memory.memory['campaign'].update(initial_sync_from=date(2026,10,16),initial_sync_to=date(2026,10,22))
    memory.memory['docs']['https://my.bjut.edu.cn/synthetic/notice']={
        'document_id':99,'body':portal.body,'revision':1}
    for _ in range(2):
        run=service.start_time_sync('incremental');row=wait(service,memory,run)
        assert row['status']=='incomplete' and row['coverage']['sweep_complete']
        assert row['coverage']['gap_count']==1 and row['coverage']['unchanged']==1
        assert row['coverage']['resumable'] is False
        assert service.resume_time_sync(run['run_id'])['reused']
    assert len(portal.calls)==16 and not builds
    assert all(call['dateFrom']=='2026-10-22' and call['listDateFrom']=='2026-10-16' for call in portal.calls)
    assert all(call['skipTitleHashes']==[HASH] for call in portal.calls if call['categories']==['院部处工作信息'])
    assert memory.memory['campaign']['initial_sync_complete'] is False
    assert str(memory.memory['campaign']['initial_sync_from'])=='2026-10-16'
    restarted=PersonalService(service.home,service.target);restarted.client=portal
    assert restarted.normal_sync_state()['gap_count']==1
    assert restarted.resume_time_sync(run['run_id'])['reused'] and len(portal.calls)==16
    portal.body='Synthetic changed body'
    run=restarted.start_time_sync('incremental');row=wait(restarted,memory,run)
    assert row['coverage']['updated']==1
    assert memory.memory['docs']['https://my.bjut.edu.cn/synthetic/notice']['document_id']==99
    assert len(builds)==1

def test_cross_day_catchup_does_not_advance_watermark_on_failure(service_fixture,monkeypatch):
    service,memory,_=service_fixture
    portal=Portal();service.client=portal
    class Later(datetime):
        @classmethod
        def now(cls,tz=None):return cls(2026,10,28,12,tzinfo=TZ).astimezone(tz or timezone.utc)
    monkeypatch.setattr('ingestion.p33_service.datetime',Later)
    portal.fail=True
    run=service.start_time_sync('incremental');row=wait(service,memory,run)
    assert not row['coverage']['sweep_complete']
    assert service.sync_journal.public()['successful_watermark']=='2026-10-22'
    assert run['date_from']=='2026-10-22' and run['date_to']=='2026-10-28'
    resumed=service.resume_time_sync(run['run_id']);row=wait(service,memory,resumed)
    assert row['coverage']['sweep_complete']
    assert service.normal_sync_state()['successful_watermark']=='2026-10-28'
    assert memory.memory['campaign']['last_incremental_on']=='2026-10-28'
    # Simulate loss of the final checkpoint write after the durable completion receipt.
    state=service._read_time_state();state['sweep_complete']=False;service._write_time_state(state)
    count=len(portal.calls)
    restored=PersonalService(service.home,service.target)
    assert restored.normal_sync_state()['successful_watermark']=='2026-10-28'
    assert restored._read_time_state()['sweep_complete']
    assert restored.resume_time_sync(resumed['run_id'])['reused'] and len(portal.calls)==count

def test_recovery_imports_a_pre_watermark_gap_that_was_never_stored(service_fixture):
    service,memory,_=service_fixture
    service.normal_sync_state()
    service.sync_journal.record_gap('校发通知',{'entry_title_sha256':OTHER},'destination_connect_failed')
    assert service.sync_journal.public()['gap_count']==2
    service.client=Portal()
    run=service.start_time_sync('incremental');row=wait(service,memory,run)
    assert row['coverage']['added']==1
    assert service.sync_journal.public()['gap_count']==1
    assert not service.sync_journal.is_pending('校发通知',OTHER)

def test_detached_failure_keeps_the_unattempted_budget_cursor(service_fixture):
    service,memory,_=service_fixture
    class MixedFailure(Portal):
        def call(self,action,payload,**kwargs):
            if payload['categories']!=['校发通知']:return super().call(action,payload,**kwargs)
            first={'url':'https://my.bjut.edu.cn/synthetic/list','offset':0,'entry_title_sha256':OTHER,
                   'reason':'destination_connect_failed'}
            pending={'url':'https://my.bjut.edu.cn/synthetic/list','offset':1}
            return {'categories':[{'category':'校发通知','pages':1,'item_count':2,
                'complete':False,'list_complete':True,'next_cursor':pending,'list_next_cursor':None,
                'failed_cursors':[first],'reason':'request_limit','enumeration_reason':None}],
                'notices':[],'failures':[{'reason':'destination_connect_failed'},{'reason':'request_limit'}],
                'request_count':2,'request_limit_hit':True}
    service.client=MixedFailure()
    run=service.start_time_sync('incremental');row=wait(service,memory,run)
    assert not row['coverage']['sweep_complete']
    assert service._read_time_state()['categories']['校发通知']['cursor']['offset']==1
    assert service.sync_journal.public()['gap_count']==2

def test_moved_resume_identity_does_not_silently_spin_or_advance(service_fixture):
    service,memory,_=service_fixture
    class Moved(Portal):
        def call(self,action,payload,**kwargs):
            return {'categories':[{'category':payload['categories'][0],'pages':1,'item_count':0,
                'complete':False,'reason':'retry_entry_moved',
                'next_cursor':{'url':'https://my.bjut.edu.cn/synthetic/list','offset':1,
                               'entry_title_sha256':OTHER}}],
                'notices':[],'failures':[],'request_count':1}
    service.client=Moved()
    run=service.start_time_sync('incremental');row=wait(service,memory,run)
    assert row['coverage']['error_code']=='retry_entry_moved'
    assert not row['coverage']['sweep_complete']
    assert service.normal_sync_state()['successful_watermark']=='2026-10-22'
