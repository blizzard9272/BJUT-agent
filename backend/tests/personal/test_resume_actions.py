"""Paused and expired jobs have one truthful action; no real portal or DB."""
import json
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest
from .test_daily_update import setup_service, _wait


def paused_incremental(tmp_path, monkeypatch, expired=True):
    service, memory, portal = setup_service(tmp_path, monkeypatch)
    portal.page_two_failures = 0
    initial = service.start_time_sync('initial', automatic=True)
    _wait(service, memory, initial['run_id'])
    monkeypatch.setattr(service, '_run_time_sync', lambda *args, **kwargs: None)
    task = service.start_time_sync('incremental', automatic=True)
    service._active = None
    state = service._read_time_state()
    state['daily_job'].update(status='paused', cancel_requested=True, stop_reason='cancelled',
                              started_at=time.time() - (2000 if expired else 5))
    state['totals']['request_count'] = 37
    memory.memory['runs'][task['run_id']]['status'] = 'incomplete'
    service._write_time_state(state)
    return service, memory, portal, state


def test_cancelled_expired_job_is_restartable_not_resumable_and_get_does_not_write(tmp_path, monkeypatch):
    service, _, _, state = paused_incremental(tmp_path, monkeypatch)
    before = service._time_sync_path.read_bytes()
    job = service.daily_update_state()['job']
    assert not job['resumable']
    assert job['restart_required'] and job['stop_reason'] == 'round_time_limit'
    assert job['totals']['request_count'] == 37
    assert service._time_sync_path.read_bytes() == before
    with pytest.raises(ValueError, match='round_time_limit'):
        service.resume_time_sync(state['run_id'])


def test_manual_new_update_archives_expired_checkpoint_and_uses_watermark(tmp_path, monkeypatch):
    service, memory, _, state = paused_incremental(tmp_path, monkeypatch)
    watermark = service.normal_sync_state()['successful_watermark']
    result = service.start_time_sync('incremental', automatic=True)
    assert result['run_id'] != state['run_id']
    assert result['date_from'] == watermark
    archives = list((service.home / 'private/time-sync-archives').glob('*.json'))
    assert len(archives) == 1
    assert json.loads(archives[0].read_text('utf-8')) == state
    assert memory.get_run(state['run_id'])['status'] == 'incomplete'
    fresh = service._read_time_state()
    assert fresh['daily_job']['started_at'] > state['daily_job']['started_at']
    assert service.normal_sync_state()['successful_watermark'] == watermark


def test_fresh_cancelled_job_keeps_original_resume_and_cannot_be_replaced(tmp_path, monkeypatch):
    service, _, _, state = paused_incremental(tmp_path, monkeypatch, expired=False)
    job = service.daily_update_state()['job']
    assert job['resumable'] and not job.get('restart_required')
    with pytest.raises(ValueError, match='sync_resume_required'):
        service.start_time_sync('incremental', automatic=True)
    assert service._read_time_state() == state
    assert not (service.home / 'private/time-sync-archives').exists()


def test_unsettled_reservation_is_counted_for_action_without_mutating_checkpoint(tmp_path, monkeypatch):
    service, _, _, state = paused_incremental(tmp_path, monkeypatch, expired=False)
    state['totals']['request_count'] = 7900
    state['request_reservation'] = {'run_id': state['run_id'], 'limit': 100}
    service._write_time_state(state)
    before = deepcopy(state)
    job = service.daily_update_state()['job']
    assert not job['resumable'] and job['restart_required']
    assert job['stop_reason'] == 'round_request_limit'
    assert service._read_time_state() == before


def test_resume_api_explains_real_limit_instead_of_missing_progress(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.p33_api import make_router
    def resume(_):
        raise ValueError('round_time_limit')
    app = FastAPI()
    app.include_router(make_router(SimpleNamespace(resume_time_sync=resume), tmp_path))
    with TestClient(app) as client:
        response = client.post('/api/p33/runs/' + 'a' * 32 + '/resume', json={})
    assert response.status_code == 409
    detail = response.json()['detail']
    assert detail['code'] == 'round_time_limit'
    assert '超时' in detail['message'] and '没有可续跑进度' not in detail['message']


def test_task_connection_failure_returns_to_update_without_claiming_body_recovery():
    from ingestion.processing_service import ProcessingManager
    row = {'id': 'a' * 64, 'stage': 'enumeration', 'reason': 'login_required',
           'state': 'pending', 'payload': {}}
    result = ProcessingManager.public(row)
    assert result['update_required'] and result['status'] == '更新中断'
    assert result['state'] == 'pending' and result['action'] is None
    row['stage'] = 'read'
    assert not ProcessingManager.public(row).get('update_required')


def test_expired_backfill_can_start_requested_dates_without_touching_normal_progress(tmp_path, monkeypatch):
    from datetime import date, timedelta
    service, memory, _, state = paused_incremental(tmp_path, monkeypatch)
    normal_before = service._time_sync_path.read_bytes()
    historical = deepcopy(state)
    historical.update(campaign_kind='backfill', run_id='9' * 32)
    memory.memory['runs'][historical['run_id']] = {'status': 'incomplete'}
    service.processing = SimpleNamespace()
    service._write_time_state(historical)
    start, end = date.today() - timedelta(days=10), date.today() - timedelta(days=8)
    result = service.start_backfill(start, end)
    assert result['date_from'] == start.isoformat() and result['date_to'] == end.isoformat()
    assert service._time_sync_path.read_bytes() == normal_before
    archived = list((service.home / 'private/time-sync-archives').glob('*.json'))
    assert len(archived) == 1 and json.loads(archived[0].read_text('utf-8')) == historical


def test_restart_refuses_changed_checkpoint_before_archiving_or_creating_a_run(tmp_path, monkeypatch):
    from datetime import date
    service, memory, _, state = paused_incremental(tmp_path, monkeypatch)
    changed = deepcopy(state)
    changed['totals']['request_count'] += 1
    service._write_time_state(changed)
    count = len(memory.memory['runs'])
    with pytest.raises(ValueError, match='sync_checkpoint_changed'):
        service._begin_time_sync('incremental', date.today(), date.today(), automatic=True, replaces=state)
    assert len(memory.memory['runs']) == count
    assert service._read_time_state() == changed
    assert not (service.home / 'private/time-sync-archives').exists()


@pytest.mark.parametrize('used,blocked', [(7967, False), (7968, True), (7972, True)])
def test_resume_includes_the_same_request_reserve_as_capture(used, blocked):
    from ingestion.daily_update import new_job, resume_limit_reason
    state = {'daily_job': new_job(), 'totals': {'request_count': used}, 'run_chain': ['one']}
    assert (resume_limit_reason(state) == 'round_request_limit') is blocked


def test_budget_reserved_for_cleanup_cannot_create_another_empty_resume(tmp_path, monkeypatch):
    service, _, _, state = paused_incremental(tmp_path, monkeypatch, expired=False)
    state['totals']['request_count'] = 7972
    state['daily_job'].update(cancel_requested=False, stop_reason='round_request_limit')
    service._write_time_state(state)
    job = service.daily_update_state()['job']
    assert job['restart_required'] and not job['resumable']
    with pytest.raises(ValueError, match='round_request_limit'):
        service.resume_time_sync(state['run_id'])
    assert service._read_time_state() == state


def test_cancelling_without_an_active_task_keeps_original_pause_reason(tmp_path, monkeypatch):
    service, _, _, state = paused_incremental(tmp_path, monkeypatch, expired=False)
    state['daily_job'].update(cancel_requested=False, stop_reason='round_request_limit')
    state['totals']['request_count'] = 7972
    service._write_time_state(state)
    before = service._time_sync_path.read_bytes()
    assert service.cancel_sync() == {'cancelling': False}
    assert service._time_sync_path.read_bytes() == before


def test_cancelling_backfill_does_not_rewrite_normal_pause(tmp_path, monkeypatch):
    import threading
    service, _, _, state = paused_incremental(tmp_path, monkeypatch, expired=False)
    normal_before = service._time_sync_path.read_bytes()
    historical = deepcopy(state)
    historical.update(campaign_kind='backfill', run_id='8' * 32)
    historical['daily_job']['cancel_requested'] = False
    service._write_time_state(historical)
    cancel = threading.Event()
    service._active = {'id': historical['run_id'], 'mode': 'time_backfill', 'cancel': cancel}
    service.client = SimpleNamespace(call=lambda *args, **kwargs: {})
    service.cancel_sync()
    assert cancel.is_set()
    assert service._read_time_state('backfill')['daily_job']['cancel_requested']
    assert service._time_sync_path.read_bytes() == normal_before
