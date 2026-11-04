"""Synthetic service and API contract checks, no portal/model/database access."""
import copy
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

HOME = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[3]
from ingestion import p33_service
from ingestion.p33_service import PersonalService
from integrations.portal_client import PortalError


@pytest.fixture
def setup_service(monkeypatch, tmp_path):
    notice = {'title': 'Synthetic notice', 'body': 'Synthetic body ' * 20,
              'url': 'https://my.bjut.edu.cn/notice/synthetic', 'category': '校发通知', 'attachments': []}
    response = {'complete': True, 'notices': [notice], 'failures': [], 'request_count': 4}
    calls = []
    service = object.__new__(PersonalService)
    service.home, service.target = tmp_path, tmp_path / 'target'
    service._guard, service._active = threading.Lock(), None
    def capture(action, payload, timeout):
        calls.append((action, payload))
        return copy.deepcopy(response)
    service.client = SimpleNamespace(call=capture)
    monkeypatch.setattr(p33_service, 'validate_portal_url', lambda value, _: value)
    monkeypatch.setattr(p33_service.store, 'start_run', lambda *args: calls.append('started'))
    monkeypatch.setattr(p33_service.store, 'finish_run', lambda *args: calls.append(('finished', args[2], args[3].copy())))
    monkeypatch.setattr(p33_service.store, 'upsert_notice', lambda *args: calls.append('saved') or 'added')
    monkeypatch.setattr(p33_service.store, 'notice_for_url', lambda *args: {'document_id': 1})
    monkeypatch.setattr(p33_service.store, 'get_notice', lambda *args: notice.copy())
    from retrieval import search as retrieval
    monkeypatch.setattr(retrieval, 'build_index', lambda *args: {'status': 'ready'})
    return service, response, calls


def test_single_import_saves_real_contract_without_claiming_category_coverage(setup_service):
    service, _, calls = setup_service
    result = service.import_one('校发通知')
    assert result['stored_matches_read'] and result['category_verified']
    assert not result['category_coverage_complete']
    assert 'title' not in result and 'body' not in result and 'url' not in result
    assert ('capture-one', {'category': '校发通知', 'index': 0}) in calls
    assert [row[1] for row in calls if isinstance(row, tuple) and row[0] == 'finished'] == ['incomplete']
    assert service.active_run() is None


@pytest.mark.parametrize('change', ['failed', 'mismatch', 'limit'])
def test_single_import_rejects_incomplete_or_wrong_category_without_writing(setup_service, change):
    service, response, calls = setup_service
    if change == 'failed': response['complete'] = False
    if change == 'mismatch': response['notices'][0]['category'] = '会议通知'
    if change == 'limit': response['request_limit_hit'] = True
    with pytest.raises(PortalError): service.import_one('校发通知')
    assert 'saved' not in calls
    assert service.active_run() is None


def test_single_import_refuses_concurrent_work(setup_service):
    service, _, calls = setup_service
    service._active = {'id': 'other', 'mode': 'manual'}
    with pytest.raises(RuntimeError, match='sync_already_running'): service.import_one('校发通知')
    assert calls == []


def test_single_api_rejects_injected_url_body_or_noninteger_index():
    from api.p33_api import SingleNoticeRequest
    from pydantic import ValidationError
    for payload in ({'url': 'https://denied.invalid'}, {'body': 'injected'}, {'index': True}, {'index': '0'}, {'category': 'other'}):
        with pytest.raises(ValidationError): SingleNoticeRequest.model_validate(payload)


@pytest.mark.parametrize('primary_hits,same_query,expected_calls', [(False,False,2),(True,False,1),(False,True,1)])
def test_native_search_zero_hit_rewrite_falls_back_to_original_only_when_needed(primary_hits, same_query, expected_calls):
    from agent.personal_graph import local_search_with_fallback
    calls = []
    original = 'Synthetic original subject and conditions'
    def executor(state, target, budget, name, arguments):
        calls.append(arguments['query'])
        found = primary_hits or (len(calls) == 2)
        return {'output': {'hits': [{'key': 'L1'}] if found else []}}
    result = local_search_with_fallback(executor, {'query': original}, None, None,
                                      {'query': original if same_query else 'Unrelated synthetic rewrite'})
    assert len(calls) == expected_calls
    if expected_calls == 2:
        assert calls[-1] == original
        assert result['output']['original_query_fallback']
