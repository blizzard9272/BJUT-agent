"""Synthetic finite job lifecycle; no real portal or database."""
from .test_time_sync import PersonalService, TZ, datetime, Path, time
from .test_time_sync import _MemoryStore, _SyntheticPortal, _Connection, _wait
from ingestion.daily_update import stop_reason, new_job
import pytest


def setup_service(tmp_path, monkeypatch):
    memory_store = _MemoryStore()
    fake_portal = _SyntheticPortal(datetime.now(TZ).date())
    monkeypatch.setattr('ingestion.p33_service.store.sync_campaign', lambda _target: dict(memory_store.memory['campaign']))
    monkeypatch.setattr('ingestion.p33_service.store.set_sync_campaign',
        lambda _target, **values: memory_store.memory['campaign'].update({
            'initial_sync_from': values.get('initial_from') or memory_store.memory['campaign']['initial_sync_from'],
            'initial_sync_to': values.get('initial_to') or memory_store.memory['campaign']['initial_sync_to'],
            'initial_sync_complete': values.get('initial_complete') if values.get('initial_complete') is not None
                else memory_store.memory['campaign']['initial_sync_complete'],
            'last_incremental_on': values.get('incremental_on') or memory_store.memory['campaign']['last_incremental_on']}))
    monkeypatch.setattr('ingestion.p33_service.store.get_settings', lambda _target: memory_store.settings())
    monkeypatch.setattr('ingestion.p33_service.store.start_run',
        lambda _target, run_id, mode, categories, start=None, end=None:
            memory_store.start_run(run_id, mode, categories, start, end))
    monkeypatch.setattr('ingestion.p33_service.store.update_run_progress',
        lambda _target, run_id, summary: memory_store.update_progress(run_id, summary))
    monkeypatch.setattr('ingestion.p33_service.store.finish_run',
        lambda _target, run_id, status, summary: memory_store.finish_run(run_id, status, summary))
    monkeypatch.setattr('ingestion.p33_service.store.get_run', lambda _target, run_id: memory_store.get_run(run_id))
    monkeypatch.setattr('ingestion.p33_service.store.update_category_status', lambda *_args: None)
    monkeypatch.setattr('ingestion.p33_service.store.notice_for_url',
        lambda _target, url: {'source_key': 'a' * 32, 'document_id': memory_store.memory['docs'][url]['document_id']})
    monkeypatch.setattr('ingestion.p33_service.store.upsert_notice',
        lambda _target, notice, run_id: memory_store.upsert(notice, run_id))
    monkeypatch.setattr('ingestion.p33_service.store.connect', lambda _target: _Connection(memory_store.memory))
    monkeypatch.setattr(PersonalService, 'ensure_index', lambda _self: {'status': 'ready'})
    monkeypatch.setattr('ingestion.p33_service.validate_portal_url', lambda value, _private: value)
    from retrieval import search as retrieval
    monkeypatch.setattr(retrieval, 'build_index', lambda _target: {'status': 'ready'})

    home = tmp_path / 'personal'
    target = tmp_path / 'isolated-target'
    service = PersonalService(home, target)
    service.client = fake_portal
    return service, memory_store, fake_portal


def test_one_start_runs_all_segments_and_refresh_recovers(tmp_path, monkeypatch):
    service, memory, portal = setup_service(tmp_path, monkeypatch)
    portal.page_two_failures = 0
    start = service.start_time_sync('initial', automatic=True)
    _wait(service, memory, start['run_id'])
    state = service._read_time_state()
    assert state['sweep_complete']
    assert len(state['run_chain']) > 1
    assert state['daily_job']['status'] == 'finished'
    reloaded = PersonalService(service.home, service.target)
    public = reloaded.daily_update_state()['job']
    assert public['sweep_complete'] and public['totals'] == state['totals']
    assert not public['resumable']
    reused = reloaded.resume_time_sync(state['run_id'])
    assert reused['reused'] and not reloaded.active_run()


def test_limits_survive_cancel_and_resume(tmp_path, monkeypatch):
    service, memory, portal = setup_service(tmp_path, monkeypatch)
    service.start_time_sync('initial', automatic=True)
    while service.active_run(): time.sleep(.01)
    state = service._read_time_state()
    assert state['daily_job']['status'] == 'paused'
    original = state['run_id']
    state['daily_job'].update(started_at=time.time()-2000, cancel_requested=True)
    service._write_time_state(state)
    with pytest.raises(ValueError, match='round_time_limit'):
        service.resume_time_sync(original)
    assert service._read_time_state()['run_id'] == original
    assert service.active_run() is None


@pytest.mark.parametrize('field,value,reason', [('request_count',8000,'round_request_limit'),
    ('time',1800,'round_time_limit'), ('segments',40,'round_segment_limit')])
def test_total_caps(field,value,reason):
    job=new_job(); state={'daily_job':job,'totals':{},'run_chain':['a']}
    if field=='time': job['started_at']=100; now=100+value
    else:
        now=job['started_at']
        if field=='segments': state['run_chain']=['a']*value
        else: state['totals'][field]=value
    assert stop_reason(state,now)==reason


def test_cancel_is_persisted_and_no_automatic_retry_of_failure(tmp_path, monkeypatch):
    service, memory, portal = setup_service(tmp_path, monkeypatch)
    original_call=portal.call
    def slow(action,payload=None,**kwargs):
        if action=='cancel': return {'cancelling': True}
        if action=='capture': time.sleep(.03)
        return original_call(action,payload,**kwargs)
    portal.call=slow
    result=service.start_time_sync('initial',automatic=True)
    service.cancel_sync()
    _wait(service,memory,result['run_id'])
    state=service._read_time_state()
    assert state['daily_job']['status']=='paused' and state['daily_job']['cancel_requested']
    before=state['totals']['request_count']
    time.sleep(.05)
    assert service._read_time_state()['totals']['request_count']==before
    resumed=service.resume_time_sync(state['run_id'])
    _wait(service,memory,resumed['run_id'])
    assert service._read_time_state()['daily_job']['started_at']==state['daily_job']['started_at']


def test_interrupted_transport_reservation_is_charged_once_before_resume(tmp_path,monkeypatch):
    from ingestion.daily_update import charge_uncertain_reservation
    state={'daily_job':new_job(),'totals':{'request_count':7900},'run':{'request_count':2},
           'request_reservation':{'run_id':'lost','limit':100},'run_chain':['lost']}
    charge_uncertain_reservation(state)
    assert state['totals']['request_count']==8000 and state['run']['request_count']==102
    assert state['request_count_is_upper_bound'] and stop_reason(state)=='round_request_limit'
    charge_uncertain_reservation(state)
    assert state['totals']['request_count']==8000


def test_transport_error_charges_budget_and_stops_automatic_retry(tmp_path,monkeypatch):
    from integrations.portal_client import PortalError
    service,memory,portal=setup_service(tmp_path,monkeypatch)
    captures=[]
    def failing(action,payload=None,**kwargs):
        if action=='capture':
            captures.append(payload['requestLimit'])
            raise PortalError('collector_unavailable')
        return {}
    portal.call=failing
    start=service.start_time_sync('initial',automatic=True)
    _wait(service,memory,start['run_id'])
    state=service._read_time_state()
    assert len(captures)==1 and state['totals']['request_count']==captures[0]
    assert state['request_count_is_upper_bound'] and not state.get('request_reservation')
    assert state['daily_job']['status']=='paused' and state['daily_job']['stop_reason']=='collector_unavailable'


def test_restart_pauses_unfinished_job_and_conservatively_settles_inflight_capture(tmp_path,monkeypatch):
    service,memory,portal=setup_service(tmp_path,monkeypatch)
    start=service.start_time_sync('initial',automatic=True)
    _wait(service,memory,start['run_id'])
    state=service._read_time_state()
    old_started=state['daily_job']['started_at'];old_total=state['totals']['request_count']
    old_uncertain=state.get('uncertain_request_allowance',0)
    old_range=(state['date_from'],state['date_to'])
    state['daily_job']['status']='running'
    state['request_reservation']={'run_id':state['run_id'],'limit':50}
    service._write_time_state(state)
    restarted=PersonalService(service.home,service.target);restarted.client=portal
    assert restarted.daily_update_state()['job']['stop_reason']=='process_stopped'
    assert restarted.active_run() is None
    portal.page_two_failures=0
    resumed=restarted.resume_time_sync(state['run_id'])
    _wait(restarted,memory,resumed['run_id'])
    after=restarted._read_time_state()
    assert after['sweep_complete'] and after['daily_job']['started_at']==old_started
    assert after['totals']['request_count']>=old_total+50
    assert after['request_count_is_upper_bound'] and after['uncertain_request_allowance']==old_uncertain+50
    assert (after['date_from'],after['date_to'])==old_range
