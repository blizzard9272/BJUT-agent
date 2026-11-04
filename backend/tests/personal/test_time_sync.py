from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys
import time

HOME = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[3]

from ingestion.p33_service import PersonalService, TZ, _category_failure_is_local, _next_time_category, _time_sync_capture_budget
from integrations.portal_client import PortalError
from ingestion.portal_categories import PORTAL_CATEGORIES


def test_old_unread_cursor_repair_keeps_history_and_campaign_range():
    from ingestion.p33_service import _repair_legacy_unread_cursors
    state = {'date_from': '2026-10-16', 'date_to': '2026-10-22', 'categories': {
        '教学通告': {'complete': False, 'body_failures': 1, 'pages': 5,
                   'failure_codes': ['notice_detail_unrecognized'],
                   'cursor': {'url': 'https://portal.test/list', 'offset': 0, 'page_number': 2}}}}
    _repair_legacy_unread_cursors(state)
    item = state['categories']['教学通告']
    assert item['cursor']['page_number'] == 1 and item['pages'] == 5
    assert item['body_failures'] == 1 and item['cursor_repair_count'] == 1
    assert 'notice_detail_unrecognized' in item['failure_codes']
    assert state['date_from'] == '2026-10-16' and state['date_to'] == '2026-10-22'
    item['cursor']['page_number'] = 3
    _repair_legacy_unread_cursors(state)
    assert item['cursor']['page_number'] == 3


def test_failed_entries_survive_pagination_caps_and_are_retried_separately():
    from ingestion.p33_service import _advance_body_retry
    failed = {'url': 'https://portal.test/list', 'page_number': 1, 'offset': 2,
              'entry_title_sha256': 'a' * 64}
    next_page = {'url': 'https://portal.test/list', 'page_number': 2, 'offset': 0}
    item = {'complete': False}
    result = {'failed_cursors': [failed], 'list_next_cursor': next_page, 'list_complete': False}
    assert _advance_body_retry(item, result, failed=True, blocked=True) is None
    assert item['failed_reads'] == [failed]
    assert _advance_body_retry(item, result, failed=True, blocked=False) == 'enumerate_next'
    assert item['cursor'] == next_page and item['failed_reads'] == [failed]
    assert _advance_body_retry(item, {'complete': True}, failed=False, blocked=False) == 'retry_wait'
    assert item['enumeration_complete'] and not item['complete'] and item['cursor'] == failed
    assert _advance_body_retry(item, {}, failed=True, blocked=False) == 'retry_wait'
    assert item['failed_reads'] == [failed] and not item['complete']
    assert _advance_body_retry(item, {}, failed=False, blocked=False) == 'retry_next'
    assert item['complete'] and item['cursor'] is None and not item['failed_reads']


def test_user_confirmed_descending_order_rechecks_range_without_replacing_campaign():
    from ingestion.p33_service import _apply_confirmed_range_order
    state={'date_from':'2026-10-16','date_to':'2026-10-22','totals':{'request_count':400},
        'categories':{'会议通知':{'complete':True,'cursor':None,'body_failures':2},
            '学校工作信息':{'complete':False,'cursor':{'page_number':58},'body_failures':3,
                'failed_reads':[{'page_number':58}]}}}
    _apply_confirmed_range_order(state)
    assert state['date_from']=='2026-10-16' and state['date_to']=='2026-10-22'
    assert state['totals']['request_count']==400 and state['publication_order']=='desc'
    assert state['prior_range_checkpoint']['学校工作信息']['failed_reads']==[{'page_number':58}]
    assert state['categories']['学校工作信息']['body_failures']==3
    assert all(not value['complete'] and value['cursor'] is None for value in state['categories'].values())
    state['categories']['学校工作信息']['complete']=True
    _apply_confirmed_range_order(state)
    assert state['categories']['学校工作信息']['complete']


class _Rows:
    def __init__(self, rows=()):
        self._rows = list(rows)

    def fetchall(self):
        return self._rows


class _Connection:
    def __init__(self, memory):
        self.memory = memory

    def execute(self, sql, *_args):
        if sql.startswith('SELECT id FROM p33_sync_runs'):
            return _Rows({'id': key} for key, row in self.memory['runs'].items()
                         if row['status'] in {'queued', 'running'})
        return _Rows()

    def close(self):
        pass


class _MemoryStore:
    def __init__(self):
        self.memory = {'runs': {}, 'docs': {}, 'campaign': {
            'initial_sync_from': None, 'initial_sync_to': None,
            'initial_sync_complete': False, 'last_incremental_on': None}}

    def start_run(self, run_id, mode, categories, start, end):
        self.memory['runs'][run_id] = {'id': run_id, 'mode': mode, 'status': 'running',
            'categories': list(categories), 'date_from': start, 'date_to': end, 'coverage': {}}

    def update_progress(self, run_id, summary):
        self.memory['runs'][run_id]['coverage'].update(summary)

    def finish_run(self, run_id, status, summary):
        row = self.memory['runs'][run_id]
        row['coverage'].update(summary)
        row['status'] = status

    def get_run(self, run_id):
        return self.memory['runs'].get(run_id)

    def settings(self):
        return {'enabled': False, 'interval_minutes': 60, 'categories': list(PORTAL_CATEGORIES),
                'page_limit': 1, 'item_limit': 20, 'request_limit': 100, 'delay_ms': 250}

    def upsert(self, notice, run_id):
        key = notice['url']
        prior = self.memory['docs'].get(key)
        if prior is None:
            self.memory['docs'][key] = {'document_id': 99, 'body': notice['body'],
                                        'revision': 1, 'last_seen_run': run_id}
            return 'added'
        if prior['body'] != notice['body']:
            prior.update(body=notice['body'], revision=prior['revision'] + 1, last_seen_run=run_id)
            return 'updated'
        prior['last_seen_run'] = run_id
        return 'unchanged'


class _SyntheticPortal:
    def __init__(self, today: date):
        self.today = today
        self.calls = []
        self.page_two_failures = 1
        self.structure_failures = 1
        self.body_a = '合成正文初始版本。' * 12
        self.body_b = '合成正文更新版本，保留同一通知身份。' * 10
        self.url = 'https://my.bjut.edu.cn/synthetic/time-window?id=1'

    def _notice(self, body):
        return {'title': '合成通知', 'body': body, 'url': self.url, 'category': '校发通知',
                'department': None, 'first_published_at': (self.today - timedelta(days=2)).isoformat(),
                'latest_published_at': (self.today - timedelta(days=1)).isoformat(),
                'list_published_at': (self.today - timedelta(days=1)).isoformat(),
                'first_published_at_raw': '首次发布时间', 'latest_published_at_raw': '最新更新时间',
                'in_scope': True, 'attachments': [], 'attachment_links_count': 0,
                'attachment_read_count': 0}

    def call(self, action, payload=None, *, timeout=900):
        payload = payload or {}
        if action == 'status':
            return {'connected': True}
        assert action == 'capture'
        self.calls.append(dict(payload))
        category = payload['categories'][0]
        is_resume = bool(payload.get('resumeCursor'))
        is_incremental = payload['dateFrom'] == self.today.isoformat()
        if category == '会议通知' and self.structure_failures:
            self.structure_failures -= 1
            raise PortalError('portal_structure_unrecognized', 'category_candidate')
        if category == '校发通知' and not is_incremental and not is_resume:
            return {'categories': [{'category': category, 'pages': 1, 'item_count': 1,
                                    'complete': False, 'reason': 'page_limit',
                                    'next_cursor': {'url': 'https://my.bjut.edu.cn/synthetic/list?page=2',
                                                    'offset': 0}}],
                    'notices': [self._notice(self.body_a)], 'failures': [],
                    'request_count': 3, 'request_limit': payload['requestLimit'], 'complete': False}
        if category == '校发通知' and is_resume and self.page_two_failures:
            self.page_two_failures -= 1
            return {'categories': [{'category': category, 'pages': 1, 'item_count': 1,
                                    'complete': False, 'reason': 'read_failed', 'next_cursor': None}],
                    'notices': [], 'failures': [{'id': 'b' * 32, 'reason': 'read_failed'}],
                    'request_count': 2, 'request_limit': payload['requestLimit'], 'complete': False}
        if category == '校发通知':
            notice = self._notice(self.body_b if is_incremental or is_resume else self.body_a)
            if is_incremental:
                notice.update(in_scope=False,overlap_verification=True)
            return {'categories': [{'category': category, 'pages': 1, 'item_count': 1,
                                    'complete': True, 'reason': None, 'next_cursor': None}],
                    'notices': [notice],
                    'failures': [], 'request_count': 2, 'request_limit': payload['requestLimit'],
                    'complete': True}
        return {'categories': [{'category': category, 'pages': 1, 'item_count': 0,
                                'complete': True, 'reason': None, 'next_cursor': None}],
                'notices': [], 'failures': [], 'request_count': 1,
                'request_limit': payload['requestLimit'], 'complete': True}


def _wait(service, store, run_id):
    deadline = time.monotonic() + 10
    while service.active_run() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert service.active_run() is None
    return store.get_run(run_id)


def test_time_sync_resumes_pages_after_failure_and_restart_then_deduplicates(tmp_path, monkeypatch):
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
    first = service.start_time_sync('initial')
    first_run = _wait(service, memory_store, first['run_id'])
    assert first_run['status'] == 'incomplete'
    state = service._read_time_state()
    assert first['date_from'] == (fake_portal.today - timedelta(days=6)).isoformat()
    assert first['date_to'] == fake_portal.today.isoformat()
    assert set(state['categories']) == set(PORTAL_CATEGORIES)
    assert state['categories']['校发通知']['cursor']['offset'] == 0
    assert len([call for call in fake_portal.calls if call['dateFrom'] == first['date_from']]) == 8
    assert sum(bool(row['complete']) for row in state['categories'].values()) == 6
    assert state['categories']['校发通知']['reason'] == 'page_limit'
    assert state['categories']['会议通知']['reason'] == 'portal_structure_unrecognized'
    assert state['categories']['会议通知']['stage'] == 'category_candidate'

    # Simulate a process stop after a durable progress checkpoint, then let startup recovery mark it incomplete.
    memory_store.memory['runs'][first['run_id']]['status'] = 'running'
    restarted = PersonalService(home, target)
    restarted.client = fake_portal
    restarted.recover_runs()
    assert memory_store.get_run(first['run_id'])['status'] == 'incomplete'
    resumed = restarted.resume_time_sync(first['run_id'])
    resumed_run = _wait(restarted, memory_store, resumed['run_id'])
    assert resumed_run['status'] == 'incomplete'
    assert any((call.get('resumeCursor') or {}).get('url', '').endswith('page=2') for call in fake_portal.calls)

    # The failed page keeps the same cursor. A second restart resumes that exact page and updates the same ID.
    memory_store.memory['runs'][resumed['run_id']]['status'] = 'running'
    restarted_again = PersonalService(home, target)
    restarted_again.client = fake_portal
    restarted_again.recover_runs()
    resumed_again = restarted_again.resume_time_sync(resumed['run_id'])
    completed = _wait(restarted_again, memory_store, resumed_again['run_id'])
    assert completed['status'] == 'complete'
    assert memory_store.memory['docs'][fake_portal.url]['document_id'] == 99
    assert memory_store.memory['docs'][fake_portal.url]['revision'] == 2
    assert memory_store.memory['campaign']['initial_sync_complete'] is True
    assert memory_store.memory['campaign']['initial_sync_to'] == fake_portal.today.isoformat()

    for _ in range(2):
        update = restarted_again.start_time_sync('incremental')
        result = _wait(restarted_again, memory_store, update['run_id'])
        assert result['status'] == 'complete'
        assert result['coverage']['unchanged'] == 1
    all_incremental = [call for call in fake_portal.calls
                       if call['dateFrom'] == fake_portal.today.isoformat()]
    assert [call['categories'][0] for call in all_incremental].count('校发通知') == 2
    assert set(call['categories'][0] for call in all_incremental) == set(PORTAL_CATEGORIES)
    assert all(call['listDateFrom'] == (fake_portal.today-timedelta(days=6)).isoformat()
               for call in all_incremental)
    assert json.loads((home / 'private' / 'time-sync-progress.json').read_text('utf-8'))['campaign_complete']


def test_category_local_coverage_failures_continue_but_global_safety_failures_stop():
    assert _category_failure_is_local('pagination_control_unverified')
    assert _category_failure_is_local('read_failed')
    assert _category_failure_is_local('list_structure_unrecognized')
    assert _category_failure_is_local('portal_structure_unrecognized')
    assert not _category_failure_is_local('login_required')
    assert not _category_failure_is_local('destination_scope_denied')
    assert not _category_failure_is_local('request_limit')


def test_time_sync_request_budget_reserves_headroom_and_resumes_categories_fairly():
    categories = ['校发通知', '会议通知', '公示公告']
    assert _time_sync_capture_budget(400, 0) == 368
    assert _time_sync_capture_budget(400, 241) == 127
    assert _time_sync_capture_budget(400, 307) == 0
    assert _time_sync_capture_budget(100, 0) == 68
    assert _next_time_category(categories, categories, {}, 1) == '会议通知'
    assert _next_time_category(categories, categories, {'会议通知': 'list_parse'}, 1) == '公示公告'
    assert _next_time_category(categories, ['校发通知'], {}, 2) == '校发通知'
    assert _next_time_category(categories, categories, dict.fromkeys(categories), 0) is None
