"""Offline recovery receipts: retain the collector's failure stage, no real portal."""
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

HOME=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(HOME/'app'),str(HOME.parents[2]/'backend')]
from processing_service import ProcessingManager
from portal_client import PortalError
from hashlib import sha256
from sync_journal import SyncJournal


@pytest.mark.parametrize('capture,expected_code,expected_stage',[
    ({'notices':[],'categories':[{'category':'校发通知','reason':'entry_locator_stale_or_ambiguous'}],'request_count':0},
     'entry_locator_stale_or_ambiguous','source_relocation'),
    ({'notices':[],'failures':[{'reason':'unverified_destination_blocked'}],'request_count':86},
     'unverified_destination_blocked','body_read'),
    ({'notices':[],'request_limit_hit':True,'request_count':200},'request_limit','request_budget'),
])
def test_failed_read_preserves_specific_reason_and_stage(tmp_path,capture,expected_code,expected_stage):
    saved=[];calls=[]
    def call(action,payload,**_):calls.append((action,payload));return capture
    service=SimpleNamespace(target=tmp_path/'target',home=tmp_path,_guard=threading.RLock(),
                            _active={'id':'b'*32},client=SimpleNamespace(call=call))
    manager=ProcessingManager(service)
    manager.repo=SimpleNamespace(finish=lambda *args,**kwargs:saved.append(kwargs))
    row={'id':'c'*64,'stage':'read','category':'校发通知','payload':{'date_from':'2026-10-10','date_to':'2026-10-15',
        'cursor':{'url':'https://my.bjut.edu.cn/synthetic-list','entry_title_sha256':'a'*64}}}
    manager._recover(row,'b'*32,threading.Event())
    assert len(calls)==1 and not saved[0]['success']
    assert saved[0]['result']['code']==expected_code
    assert saved[0]['result']['stage']==expected_stage
    assert service._active is None


def test_failed_read_does_not_expose_raw_capture_content(tmp_path):
    from processing_service import capture_read_evidence
    capture={'notices':[],'categories':[{'category':'校发通知','reason':'https://private.invalid/token'}],
        'failures':[{'reason':'unclassified private body','body':'private content'}], 'raw_body':'private content'}
    result=capture_read_evidence(capture,'校发通知','a'*64)
    assert result['code']=='processing_source_identity_unconfirmed'
    assert 'private' not in str(result) and 'token' not in str(result)


@pytest.mark.parametrize('reason,label',[('external_destination_blocked','微信公众号'),('destination_unverified',None)])
def test_confirmed_external_link_is_manual_not_resolved_and_cannot_recover(tmp_path,reason,label):
    import json
    title='Synthetic external notice'
    digest=sha256(title.encode()).hexdigest()
    journal=SyncJournal(tmp_path,lambda path,value:(path.parent.mkdir(parents=True,exist_ok=True),path.write_text(json.dumps(value))))
    cursor={'url':'https://my.bjut.edu.cn/synthetic-list','entry_title_sha256':digest,
        'date_from':'2026-10-10','date_to':'2026-10-15'}
    journal.record_gap('校发通知',cursor,'unverified_destination_blocked',legacy=True)
    proof={'entry_title_sha256':digest,'decision':'deny','reason':reason,
        'policy_sha256':'a'*64,'destination_sha256':'b'*64,'destination_kind':'external' if label else 'other','destination_label':label}
    capture={'notices':[],'failures':[{'reason':reason,'title':title,'restriction_evidence':proof}],'request_count':5}
    saved=[]
    service=SimpleNamespace(target=tmp_path/'target',home=tmp_path,_guard=threading.RLock(),_active={'id':'c'*32},
        client=SimpleNamespace(call=lambda *a,**kw:capture),sync_journal=journal,historical_journal=SyncJournal(tmp_path,journal.writer,'backfill'),
        _read_time_state=lambda *a:{'date_from':'2026-10-10','date_to':'2026-10-15'})
    manager=ProcessingManager(service)
    manager.repo=SimpleNamespace(finish=lambda *a,**kw:saved.append(kw),rows=lambda:[],ready=lambda:None,request=lambda _:None)
    row={'id':'d'*64,'stage':'read','category':'校发通知','payload':{'cursor':cursor,'date_from':'2026-10-10','date_to':'2026-10-15'}}
    manager._recover(row,'c'*32,threading.Event())
    assert not saved[0]['success'] and saved[0]['result']['restriction_confirmed']
    assert manager.listing(state='pending')['total']==0
    manual=manager.listing(state='manual')
    assert manual['total']==1 and manual['items'][0]['manual_required'] and not manual['items'][0]['action']
    assert manual['items'][0]['title']==title
    with pytest.raises(ValueError,match='processing_recovery_not_allowed'):
        manager.start_recovery(manual['items'][0]['id'],manual['items'][0]['revision'],'e'*32,True)
    assert manager.listing(state='resolved')['total']==0
    assert manager.listing(state='all')['total']==1
    gap=next(iter(journal.read()['gaps'].values()))
    assert gap['state']=='restricted' and not gap['automatic_retry'] and gap['original_reason']=='unverified_destination_blocked'
    assert not journal.public()['body_coverage_complete'] and journal.public()['gap_count']==1


def test_uncorrelated_denial_does_not_move_an_unread_notice_to_manual():
    from processing_service import capture_read_evidence
    proof={'entry_title_sha256':'b'*64,'decision':'deny','reason':'external_destination_blocked',
        'policy_sha256':'a'*64,'destination_sha256':'b'*64,'destination_kind':'external'}
    assert capture_read_evidence({'notices':[],'failures':[{'restriction_evidence':proof}]},'校发通知','a'*64)['restriction_evidence'] is None
    proof['entry_title_sha256']='a'*64
    proof.pop('policy_sha256')
    assert capture_read_evidence({'notices':[],'failures':[{'restriction_evidence':proof}]},'校发通知','a'*64)['restriction_evidence'] is None


def test_legacy_baseline_gap_keeps_its_original_range_after_new_updates(tmp_path):
    import json
    journal=SyncJournal(tmp_path,lambda path,value:(path.parent.mkdir(parents=True,exist_ok=True),path.write_text(json.dumps(value))))
    journal.record_gap('校发通知',{'url':'https://my.bjut.edu.cn/synthetic-list','entry_title_sha256':'a'*64},'unverified_destination_blocked',legacy=True)
    value=journal.read();value['baseline']={'date_from':'2026-10-16','date_to':'2026-10-22'};journal.save(value)
    service=SimpleNamespace(target=tmp_path/'target',home=tmp_path,sync_journal=journal,
        historical_journal=SyncJournal(tmp_path,journal.writer,'backfill'),
        _read_time_state=lambda *a:{'date_from':'2026-10-22','date_to':'2026-10-29'})
    manager=ProcessingManager(service);manager.repo=SimpleNamespace(rows=lambda:[],ready=lambda:None)
    payload=manager.all_rows()[0]['payload']
    assert (payload['date_from'],payload['date_to'])==('2026-10-16','2026-10-22')
