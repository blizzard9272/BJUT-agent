"""Public-web search/read: local policy, privacy screen, tool results and citations.

These are short simulated checks. No Firecrawl or model request leaves the machine:
``_firecrawl`` and the model gateway are replaced with in-process stubs.
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import rag_agent as a
from agent import rag_graph
from security import web_scope
from integrations.llm_client import ModelError

BODY = ('北京工业大学2027年硕士研究生招生章程\n\n'
        '第一章 总则。学校全称：北京工业大学，招生单位代码：10005。\n'
        '第二章 报考条件。报名时间以教育部公布为准。\n') * 4
URL = 'https://www.bjut.edu.cn/zhaosheng/yjs/2027.html'


def policy(tmp_path, **changes):
    now = datetime.now(timezone.utc)
    value = {'version': 1, 'approved': True, 'data_class': 'public_web_only',
             'batch_id': 'p3w-test', 'domains': ['bjut.edu.cn'],
             'max_searches': 5, 'max_reads': 10, 'max_credits': 20,
             'started_at': (now - timedelta(minutes=5)).isoformat(),
             'expires_at': (now + timedelta(hours=1)).isoformat()}
    value.update(changes)
    path = tmp_path / 'web-policy.json'
    path.write_text(json.dumps(value), 'utf-8')
    return path


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv('BJUT_WEB_POLICY_FILE', raising=False)
    web_scope.SESSION.set(False)
    yield
    from agent import personal_graph
    personal_graph.uninstall()


def test_web_scope_requires_an_approved_batch(tmp_path, monkeypatch):
    assert web_scope.configuration() is None
    assert web_scope.permits() is False
    for broken in ({'approved': False}, {'data_class': 'public_and_private'},
                   {'domains': ['example.com']}, {'max_credits': 10_000}):
        monkeypatch.setenv('BJUT_WEB_POLICY_FILE', str(policy(tmp_path, **broken)))
        with pytest.raises(ModelError) as error:
            web_scope.configuration()
        assert error.value.code == 'web_scope_denied'
    started = datetime.now(timezone.utc) - timedelta(hours=2)
    expired = datetime.now(timezone.utc) - timedelta(hours=1)
    monkeypatch.setenv('BJUT_WEB_POLICY_FILE', str(policy(tmp_path, started_at=started.isoformat(),
                                                          expires_at=expired.isoformat())))
    with pytest.raises(ModelError):
        web_scope.configuration()


def test_web_scope_session_opens_only_with_a_valid_batch(tmp_path, monkeypatch):
    with pytest.raises(ModelError):
        with web_scope.session(None):
            pass
    monkeypatch.setenv('BJUT_WEB_POLICY_FILE', str(policy(tmp_path)))
    assert web_scope.permits() is False
    with web_scope.session(None):
        assert web_scope.permits() is True


def test_allowed_url_stays_on_public_official_hosts(tmp_path, monkeypatch):
    monkeypatch.setenv('BJUT_WEB_POLICY_FILE', str(policy(tmp_path)))
    assert web_scope.allowed_url('https://www.bjut.edu.cn/a') is True
    assert web_scope.allowed_url('https://bjut.edu.cn/a') is True
    for value in ('http://www.bjut.edu.cn/a', 'https://my.bjut.edu.cn/a',
                  'https://bjut.edu.cn.evil.example/a', 'https://example.com/a',
                  'https://user:pass@www.bjut.edu.cn/a', 'https://www.bjut.edu.cn:8443/a'):
        assert web_scope.allowed_url(value) is False


def test_private_text_and_credentials_never_enter_a_public_query():
    private = '内部会议纪要：拟于下周讨论实验室设备采购预算调整方案'
    assert web_scope.screen('北京工业大学2027年硕士研究生招生章程') is True
    assert web_scope.screen('实验室设备采购预算调整方案是否公开', [private]) is False
    assert web_scope.screen('查一下 sk-1234567890abcdefghij 对应的信息') is False
    assert web_scope.screen('读取 http://127.0.0.1:8080/admin 的内容') is False
    assert web_scope.screen('读取 https://www.bjut.edu.cn/zhaosheng 的内容') is True


def tool_state(**changes):
    state = {'query': '北京工业大学2027年硕士研究生招生章程', 'local': {}, 'external': {},
             'url_map': {}, 'read_cache': {}, 'searched_local_queries': [], 'latest_local_year': None,
             'force_finalize': False, 'web_notice': None, 'explicit_web': True, 'query_urls': [],
             'provided_urls': [], 'requested_year': 2027, 'searches': 0, 'reads': 0,
             'expanded_reads': {}, 'messages': [{'role': 'user', 'content': '北京工业大学2027年硕士研究生招生章程'}]}
    state.update(changes)
    return state


def test_web_search_candidates_are_bounded_and_official(monkeypatch):
    seen = {}

    def firecrawl(budget, kind, body, credits):
        seen.update(kind=kind, body=body)
        return {'success': True, 'data': {'web': [
            {'title': '2027年硕士研究生招生章程', 'url': URL, 'description': '招生章程全文'},
            {'title': '校外转载', 'url': 'https://example.com/x', 'description': '不应出现'},
        ]}}, 2

    monkeypatch.setattr(a, '_firecrawl', firecrawl)
    state = tool_state()
    update = a.execute_tool(state, None, None, 'web_search', {'query': '招生章程'})
    assert seen['kind'] == 'search'
    assert seen['body']['limit'] == 5
    assert seen['body']['includeDomains'] == ['bjut.edu.cn']
    assert seen['body']['query'] == '招生章程'
    assert update['searches'] == 1
    assert [row['url'] for row in update['output']['results']] == [URL]
    assert update['url_map'] == {'U:' + URL: URL}


def test_empty_search_is_reported_without_an_answer(monkeypatch):
    monkeypatch.setattr(a, '_firecrawl',
                        lambda budget, kind, body, credits: ({'success': True, 'data': {'web': []}}, 2))
    update = a.execute_tool(tool_state(searches=1), None, None, 'web_search', {'query': '招生章程'})
    assert update['output']['status'] == 'no_results'
    assert '未在官网检索到' in update['web_notice']
    assert update['force_finalize'] is True


def test_private_text_in_an_earlier_user_turn_is_kept_local(monkeypatch):
    called = {'n': 0}

    def firecrawl(*args, **kwargs):
        called['n'] += 1
        raise AssertionError('public search must not be called')

    monkeypatch.setattr(a, '_firecrawl', firecrawl)
    private = '内部会议纪要：拟于下周讨论实验室设备采购预算调整方案'
    query = '实验室设备采购预算调整方案是否公开'
    state = tool_state(query=query, messages=[
        {'role': 'system', 'content': 'x'},
        {'role': 'user', 'content': private},
        {'role': 'user', 'content': query},
    ])
    update = a.execute_tool(state, None, None, 'web_search', {'query': '实验室设备采购预算调整方案是否公开'})
    assert called['n'] == 0
    assert update['output']['status'] == 'blocked'
    assert update['force_finalize'] is True
    assert '本地处理' in update['web_notice']


def test_library_evidence_alone_does_not_block_a_public_search(monkeypatch):
    monkeypatch.setattr(a, '_firecrawl',
                        lambda budget, kind, body, credits: ({'success': True, 'data': {'web': []}}, 2))
    state = tool_state(local={'L:1': ('L1', {
        'title': '招生章程',
        'excerpt': '北京工业大学2027年硕士研究生招生章程报考条件与报名时间以教育部通知为准',
        'source_kind': 'web',
        'url': URL,
    })})
    update = a.execute_tool(state, None, None, 'web_search', {'query': '招生章程'})
    assert update['output']['status'] == 'no_results'


def test_current_question_carrying_private_evidence_is_kept_local(monkeypatch):
    called = {'n': 0}

    def firecrawl(*args, **kwargs):
        called['n'] += 1
        raise AssertionError('public search must not receive private text')

    monkeypatch.setattr(a, '_firecrawl', firecrawl)
    private = '校内设备采购评审记录：拟采购高性能计算节点十二台，预算一百二十万元'
    query = '校内设备采购评审记录拟采购高性能计算节点十二台预算是否公开'
    state = tool_state(query=query, local={'L:1': ('L1', {
        'title': '采购评审记录',
        'excerpt': private,
        'source_kind': 'file',
        'file_name': '采购评审记录.docx',
    })})
    update = a.execute_tool(state, None, None, 'web_search',
                            {'query': '校内设备采购评审记录：拟采购高性能计算节点十二台'})
    assert called['n'] == 0
    assert update['output']['status'] == 'blocked'
    assert update['force_finalize'] is True


def test_read_url_keeps_page_text_as_only_citable_evidence(monkeypatch):
    monkeypatch.setattr(a, '_firecrawl', lambda *args, **kwargs: (
        {'success': True, 'data': {'markdown': BODY,
                                   'metadata': {'title': '2027年硕士研究生招生章程', 'sourceURL': URL,
                                                'statusCode': 200}}}, 1))
    state = tool_state(query_urls=[URL])
    update = a.execute_tool(state, None, None, 'read_url', {'url': URL})
    assert update['reads'] == 1
    output = update['output']
    assert output['status'] == 'ok' and output['url'] == URL
    assert output['body'].startswith('北京工业大学2027年硕士研究生招生章程')
    key, source = update['external']['E:' + URL]
    assert key == 'E1' and source['origin'] == 'external' and source['source_kind'] == 'web'
    assert source['_sha256'] and source['locator'] == '北工大官网网页正文'


def test_model_chosen_page_is_read_and_reads_are_capped(monkeypatch):
    second = 'https://www.bjut.edu.cn/b.html'
    calls = []

    def firecrawl(budget, kind, body, credits):
        calls.append(body.get('url'))
        return {'success': True, 'data': {'markdown': BODY,
                                          'metadata': {'title': '页面正文', 'sourceURL': body.get('url'),
                                                       'statusCode': 200}}}, 1

    monkeypatch.setattr(a, '_firecrawl', firecrawl)
    state = tool_state(url_map={'U:' + URL: URL, 'U:' + second: second}, searches=1)
    update = a.execute_tool(state, None, None, 'read_url', {'url': second})
    assert update['output']['url'] == second and calls == [second]
    assert list(update['external']) == ['E:' + second]
    capped = tool_state(reads=3, url_map={'U:' + URL: URL})
    update = a.execute_tool(capped, None, None, 'read_url', {'url': URL})
    assert update['output']['status'] == 'turn_limit_reached' and update['reads'] == 3
    assert calls == [second]


def test_read_url_rejects_offsite_redirect(monkeypatch):
    monkeypatch.setattr(a, '_firecrawl', lambda *args, **kwargs: (
        {'success': True, 'data': {'markdown': BODY,
                                   'metadata': {'title': '转载', 'sourceURL': 'https://example.com/x'}}}, 1))
    state = tool_state(query_urls=[URL])
    update = a.execute_tool(state, None, None, 'read_url', {'url': URL})
    assert update['output']['status'] == 'rejected'
    assert update['external'] == {}


def test_denied_or_exhausted_budget_is_reported_not_raised(monkeypatch):
    def denied(*args, **kwargs):
        raise ModelError('web_budget_exhausted')

    monkeypatch.setattr(a, '_firecrawl', denied)
    state = tool_state()
    update = a.execute_tool(state, None, None, 'web_search', {'query': '招生章程'})
    assert update['output']['status'] == 'denied'
    assert '额度已用完' in update['web_notice']
    assert update['force_finalize'] is True


def test_new_messages_are_user_facing_chinese():
    for code in ('web_scope_denied', 'web_budget_exhausted', 'web_query_blocked', 'firecrawl_no_page_read'):
        message = a._message(code)
        assert message and message != code
        assert all(ord(char) < 128 for char in message) is False


def test_web_tools_are_only_exposed_when_enabled():
    from agent import personal_graph
    personal_graph.install()
    assert set(rag_graph.tools_for(lambda name, args: {}, None)) == {'local_search'}
    assert set(rag_graph.tools_for(lambda name, args: {}, {'web_enabled': True})) == {
        'local_search', 'web_search', 'read_url'}
    assert rag_graph.new_state('问题', [], 'a' * 32, 'b' * 32, 0, web=True)['web_enabled'] is True
    assert rag_graph.new_state('问题', [], 'a' * 32, 'b' * 32, 0)['web_enabled'] is False


class FakeBudget:
    def __init__(self, path=None, run_id=None):
        self.path = path
        self.used = {}

    def reserve(self, provider, request_type, **kwargs):
        self.used[provider] = self.used.get(provider, 0) + 1

    def settle(self, *args, **kwargs):
        pass

    def uncertain(self, *args, **kwargs):
        pass

    def snapshot(self):
        return {'status': 'tracked', 'model_requests': self.used.get('model', 0),
                'firecrawl_searches': self.used.get('firecrawl_search', 0),
                'firecrawl_reads': self.used.get('firecrawl_read', 0),
                'firecrawl_credits': 0, 'status_detail': 'test'}


def test_provided_official_url_is_read_then_cited(monkeypatch, tmp_path):
    from agent import personal_graph
    from integrations import local_model
    personal_graph.install()
    monkeypatch.setenv('BJUT_WEB_POLICY_FILE', str(policy(tmp_path)))
    monkeypatch.setattr(web_scope, 'configuration',
                        lambda target=None: {'domains': ['bjut.edu.cn'], 'started_at': '', 'max_searches': 5})
    monkeypatch.setattr(a, 'RagBudget', FakeBudget)
    monkeypatch.setattr(a, 'Settings', SimpleNamespace(
        load=lambda: SimpleNamespace(model='mock-cloud', base_url='http://mock.invalid', request_timeout_seconds=30)))
    monkeypatch.setattr(a, '_firecrawl', lambda *args, **kwargs: (
        {'success': True, 'data': {'markdown': BODY,
                                   'metadata': {'title': '2027年硕士研究生招生章程', 'sourceURL': URL,
                                                'statusCode': 200}}}, 1))
    calls = []

    def gateway(target, messages, choice, json_mode, schemas):
        calls.append(json_mode)
        if json_mode:
            raw = {'content': json.dumps({'paragraphs': [
                {'text': '北京工业大学2027年硕士研究生招生章程已经发布，报考条件与报名时间以教育部通知为准。',
                 'citations': ['E1']}], 'unknowns': []})}
        else:
            raw = {'content': '已阅读官网正文。'}
        return raw, 'stop', {'prompt_tokens': 10, 'completion_tokens': 10, 'total_tokens': 20}

    monkeypatch.setattr(local_model, 'call', gateway)
    query = '请依据 ' + URL + ' 总结2027年硕士研究生招生章程的要点'
    result = rag_graph.ask(query, tmp_path / 'test.db', None, web=True)
    assert result['status'] == 'ok', result
    assert result['sources'] and result['sources'][0]['origin'] == 'external'
    assert result['sources'][0]['url'] == URL
    assert result['sources'][0]['document_id'] is None
    assert result['paragraphs'][0]['source_ids'] == [1]
    assert calls == [False, True]


def test_firecrawl_endpoints_need_an_open_web_session(monkeypatch, tmp_path):
    from security import personal_network
    search = web_scope.ENDPOINT + '/v2/search'
    scrape = web_scope.ENDPOINT + '/v2/scrape'
    assert personal_network.web_request_allowed(search, 'POST') is False
    monkeypatch.setenv('BJUT_WEB_POLICY_FILE', str(policy(tmp_path)))
    assert personal_network.web_request_allowed(search, 'POST') is False
    with web_scope.session(None):
        assert personal_network.web_request_allowed(search, 'POST') is True
        assert personal_network.web_request_allowed(scrape, 'POST') is True
        assert personal_network.web_request_allowed(search, 'GET') is False
        assert personal_network.web_request_allowed(search + '?limit=5', 'POST') is False
        assert personal_network.web_request_allowed(web_scope.ENDPOINT + '/v2/crawl', 'POST') is False
        assert personal_network.web_request_allowed('https://api.firecrawl.dev.evil.example/v2/search', 'POST') is False
    assert personal_network.web_request_allowed(search, 'POST') is False


def test_web_limits_are_per_batch_and_survive_restart(monkeypatch, tmp_path):
    import sqlite3
    db = tmp_path / 'ledger.db'

    def connect():
        connection = sqlite3.connect(db)
        connection.row_factory = sqlite3.Row
        return connection

    with connect() as c:
        c.execute("CREATE TABLE rag_requests (request_id TEXT PRIMARY KEY, provider TEXT NOT NULL, "
                  "status TEXT NOT NULL, reserved_credits INTEGER NOT NULL DEFAULT 0, actual_credits INTEGER, "
                  "created_at TEXT NOT NULL)")
    monkeypatch.setattr(web_scope, 'configuration',
                        lambda target=None: {'batch_id': 'B1', 'max_searches': 2, 'max_reads': 2, 'max_credits': 4})
    with connect() as c:
        web_scope.enforce_limits(c, None, 'firecrawl_search', 2)
        c.execute("INSERT INTO rag_requests(request_id,provider,status,reserved_credits,actual_credits,created_at,web_batch)"
                  " VALUES('r1','firecrawl_search','settled',2,2,'2026-11-06T18:00:00+08:00','B1')")
        # Another batch (and a legacy row without a batch) never consumes this batch's quota.
        c.execute("INSERT INTO rag_requests(request_id,provider,status,reserved_credits,actual_credits,created_at,web_batch)"
                  " VALUES('o1','firecrawl_search','settled',9,9,'2026-11-06T10:00:00+00:00','B0')")
        c.execute("INSERT INTO rag_requests(request_id,provider,status,reserved_credits,actual_credits,created_at)"
                  " VALUES('o2','firecrawl_read','settled',9,9,'2026-11-06T10:00:00+00:00')")
    # Restart: a new connection still sees the batch usage persisted in the ledger.
    with connect() as c:
        web_scope.enforce_limits(c, None, 'firecrawl_search', 2)
        c.execute("INSERT INTO rag_requests(request_id,provider,status,reserved_credits,actual_credits,created_at,web_batch)"
                  " VALUES('r2','firecrawl_search','settled',2,2,'2026-11-06T10:00:00Z','B1')")
    with connect() as c:
        with pytest.raises(ModelError) as error:
            web_scope.enforce_limits(c, None, 'firecrawl_search', 2)
        assert error.value.code == 'web_budget_exhausted'
        with pytest.raises(ModelError) as error:
            web_scope.enforce_limits(c, None, 'firecrawl_read', 1)
        assert error.value.code == 'web_budget_exhausted'


def test_reserved_web_request_binds_its_batch(monkeypatch, tmp_path):
    import sqlite3
    from persistence import rag_budget as budget

    db = tmp_path / 'budget.db'
    monkeypatch.setenv('BJUT_RAG_BUDGET_DB', str(db))
    monkeypatch.setenv('BJUT_RAG_RUN_ID', 'run-web')
    budget.initialize(db, 'run-web')
    monkeypatch.setattr(web_scope, 'configuration',
                        lambda target=None: {'batch_id': 'B7', 'max_searches': 3, 'max_reads': 3, 'max_credits': 6})
    token = web_scope.SESSION.set(True)
    try:
        reservation = budget.RagBudget(db).reserve('firecrawl_search', 'search', payload_bytes=20, credits=2)
        budget.RagBudget(db).settle(reservation, credits=2)
    finally:
        web_scope.SESSION.reset(token)
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    row = connection.execute("SELECT web_batch,status,actual_credits FROM rag_requests WHERE request_id=?",
                             (reservation,)).fetchone()
    assert row['web_batch'] == 'B7' and row['status'] == 'settled' and row['actual_credits'] == 2


def test_failed_page_read_is_reported_without_sources(monkeypatch, tmp_path):
    from agent import personal_graph
    personal_graph.install()
    monkeypatch.setenv('BJUT_WEB_POLICY_FILE', str(policy(tmp_path)))
    monkeypatch.setattr(web_scope, 'configuration',
                        lambda target=None: {'domains': ['bjut.edu.cn'], 'started_at': '', 'max_searches': 5})
    monkeypatch.setattr(a, 'RagBudget', FakeBudget)
    monkeypatch.setattr(a, 'Settings', SimpleNamespace(
        load=lambda: SimpleNamespace(model='mock-cloud', base_url='http://mock.invalid', request_timeout_seconds=30)))
    monkeypatch.setattr(a, '_firecrawl', lambda *args, **kwargs: (_ for _ in ()).throw(ModelError('firecrawl_unavailable')))
    result = rag_graph.ask('请读取 ' + URL + ' 并总结', tmp_path / 'test.db', None, web=True)
    assert result['status'] == 'error'
    assert result['error_code'] == 'firecrawl_unavailable'
    assert result['sources'] == []
    assert '官网' in result['message'] and result['paragraphs'] == []


def test_diagnostic_scrape_is_refused_by_the_batch_budget(monkeypatch, tmp_path):
    from persistence.rag_budget import BudgetError

    monkeypatch.setenv('BJUT_WEB_POLICY_FILE', str(policy(tmp_path)))
    monkeypatch.setenv('FIRECRAWL_API_KEY', 'fc-test-key')
    monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED', 'true')
    monkeypatch.setattr(a, 'ENV_FILE', tmp_path / 'missing.env')
    monkeypatch.setattr(web_scope, 'configuration',
                        lambda target=None: {'batch_id': 'B9', 'domains': ['bjut.edu.cn'],
                                             'started_at': '', 'max_searches': 1, 'max_reads': 1})

    class Exhausted(FakeBudget):
        def reserve(self, *args, **kwargs):
            raise BudgetError('web_budget_exhausted')

    with web_scope.session(None):
        with pytest.raises(ModelError) as error:
            a._firecrawl(Exhausted(), 'read', {'url': URL, 'formats': ['markdown']}, 1)
    assert error.value.code == 'web_budget_exhausted'




def service_policy(tmp_path, **changes):
    value = {'version': 2, 'enabled': True, 'domains': ['bjut.edu.cn'],
             'limits': {'searches_per_request': 1, 'reads_per_request': 3,
                        'tool_rounds': 5, 'timeout_seconds': 25},
             'daily': {'max_searches': 2, 'max_reads': 4, 'max_credits': 6}}
    value.update(changes)
    path = tmp_path / 'web-service.json'
    path.write_text(json.dumps(value), 'utf-8')
    return path


def test_service_config_needs_no_expiry_or_batch(tmp_path, monkeypatch):
    monkeypatch.setenv('BJUT_WEB_POLICY_FILE', str(service_policy(tmp_path)))
    value = web_scope.configuration()
    assert value['mode'] == 'daily' and value['enabled'] is True
    assert value['day'] == web_scope.local_day()
    assert web_scope.request_limits() == {'searches_per_request': 1, 'reads_per_request': 3,
                                          'tool_rounds': 5, 'timeout_seconds': 25}
    with web_scope.session(None):
        assert web_scope.permits() is True


def test_disabled_service_config_refuses_a_session(tmp_path, monkeypatch):
    monkeypatch.setenv('BJUT_WEB_POLICY_FILE', str(service_policy(tmp_path, enabled=False)))
    with pytest.raises(ModelError) as error:
        with web_scope.session(None):
            pass
    assert error.value.code == 'web_disabled'
    assert web_scope.permits() is False
    assert a._message('web_disabled') != a._message('web_budget_exhausted')


def test_daily_quota_counts_one_calendar_day_across_restarts(tmp_path, monkeypatch):
    db = tmp_path / 'daily.db'
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE rag_requests (request_id TEXT, provider TEXT, status TEXT,"
                       " reserved_credits INTEGER, actual_credits INTEGER, usage_day TEXT)")
    for index in range(2):
        connection.execute("INSERT INTO rag_requests VALUES(?,?,?,?,?,?)",
                           ('today-%d' % index, 'firecrawl_search', 'settled', 2, 2, '2026-11-08'))
    for index in range(5):
        connection.execute("INSERT INTO rag_requests VALUES(?,?,?,?,?,?)",
                           ('old-%d' % index, 'firecrawl_search', 'settled', 2, 2, '2026-11-07'))
    connection.commit()
    config = {'mode': 'daily', 'day': '2026-11-08', 'domains': ['bjut.edu.cn'],
              'daily': {'max_searches': 2, 'max_reads': 4, 'max_credits': 6}}
    monkeypatch.setattr(web_scope, 'configuration', lambda target=None: config)
    with pytest.raises(ModelError) as error:
        web_scope.enforce_limits(connection, None, 'firecrawl_search', 2)
    assert error.value.code == 'web_budget_exhausted'
    # Yesterday's usage does not leak into today.
    assert web_scope.enforce_limits(connection, None, 'firecrawl_read', 1) is None
    connection.close()
    # A new connection (service restart) still sees the same day's usage.
    restarted = sqlite3.connect(db)
    restarted.row_factory = sqlite3.Row
    with pytest.raises(ModelError):
        web_scope.enforce_limits(restarted, None, 'firecrawl_search', 2)
    restarted.close()


def test_daily_reservation_stamps_the_local_day(tmp_path, monkeypatch):
    from persistence import rag_budget as budget

    db = tmp_path / 'stamp.db'
    monkeypatch.setenv('BJUT_RAG_BUDGET_DB', str(db))
    monkeypatch.setenv('BJUT_RAG_RUN_ID', 'run-daily')
    budget.initialize(db, 'run-daily')
    monkeypatch.setattr(web_scope, 'configuration', lambda target=None: {
        'mode': 'daily', 'day': web_scope.local_day(), 'domains': ['bjut.edu.cn'],
        'daily': {'max_searches': 2, 'max_reads': 4, 'max_credits': 6}})
    token = web_scope.SESSION.set(True)
    try:
        reservation = budget.RagBudget(db).reserve('firecrawl_read', 'read', payload_bytes=10, credits=1)
    finally:
        web_scope.SESSION.reset(token)
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    row = connection.execute('SELECT usage_day,web_batch FROM rag_requests WHERE request_id=?',
                             (reservation,)).fetchone()
    assert row['usage_day'] == web_scope.local_day()
    assert row['web_batch'] is None


def test_the_query_written_by_the_model_is_what_leaves_the_machine(monkeypatch):
    seen = {}
    monkeypatch.setattr(a, '_firecrawl', lambda budget, kind, body, credits: (
        seen.update(body) or ({'success': True, 'data': {'web': []}}, 2)))
    question = '北京工业大学2026年硕士研究生招生章程'
    update = a.execute_tool(tool_state(query=question), None, None, 'web_search',
                            {'query': '  北京工业大学   2026年 硕士  网上报名时间  '})
    assert seen['query'] == '北京工业大学 2026年 硕士 网上报名时间'
    assert update['searches'] == 1


def test_a_rewrite_that_changes_the_year_never_leaves_the_machine(monkeypatch):
    calls = []
    monkeypatch.setattr(a, '_firecrawl', lambda *args, **kwargs: calls.append(args))
    state = tool_state(query='北京工业大学2026年硕士研究生招生章程')
    update = a.execute_tool(state, None, None, 'web_search',
                            {'query': '北京工业大学2025年硕士研究生招生章程'})
    assert calls == [] and update['output']['status'] == 'blocked'
    assert update['force_finalize'] is True


def test_a_second_search_is_allowed_then_the_budget_stops_it(monkeypatch):
    queries = []
    monkeypatch.setattr(a, '_firecrawl', lambda budget, kind, body, credits: (
        queries.append(body['query']) or ({'success': True, 'data': {'web': []}}, 2)))
    state = tool_state(searches=1)
    update = a.execute_tool(state, None, None, 'web_search', {'query': '招生章程 报名'})
    assert update['searches'] == 2 and queries == ['招生章程 报名']
    assert update['output']['searches_remaining'] == 0
    capped = tool_state(searches=2)
    update = a.execute_tool(capped, None, None, 'web_search', {'query': '招生章程 时间'})
    assert update['output']['status'] == 'turn_limit_reached' and queries == ['招生章程 报名']


def test_an_empty_query_is_not_sent(monkeypatch):
    monkeypatch.setattr(a, '_firecrawl', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('no call')))
    update = a.execute_tool(tool_state(), None, None, 'web_search', {'query': '  '})
    assert update['output']['status'] == 'bad_arguments'
    assert update['searches'] == 0


def test_web_mode_lets_the_model_choose_the_first_tool():
    from agent import personal_graph

    personal_graph.install()
    sent = []

    class Response:
        content = ''
        tool_calls = [{'id': 'call-1', 'name': 'web_search',
                       'args': {'query': '北京工业大学2026年硕士研究生招生章程'}}]

    workflow = SimpleNamespace(target=None, settings=SimpleNamespace(model='m'),
                               budget=SimpleNamespace(snapshot=lambda: {}),
                               model=lambda state, key, messages, choice='auto', **kwargs: (
                                   sent.append(choice) or Response()))
    state = {'query': '2026年北工大硕士研究生招生报名时间', 'messages': [{'role': 'system', 'content': 'x'},
             {'role': 'user', 'content': '2026年北工大硕士研究生招生报名时间'}],
             'tool_names': [], 'rounds': 0, 'plan_calls': 0, 'web_enabled': True,
             'web_notice': None, 'searches': 0, 'reads': 0, 'url_map': {}, 'query_urls': [],
             'pending_call': None, 'route': 'plan', 'search_topic': None}
    import agent.rag_graph as graph
    original = graph.wire
    graph.wire = lambda messages: list(messages)
    try:
        rag_graph.Workflow.plan(workflow, state)
    finally:
        graph.wire = original
    assert state['route'] == 'tools'
    assert state['pending_call']['name'] == 'web_search'
    assert sent == ['auto']


def test_answering_from_snippets_alone_is_refused():
    from agent import personal_graph

    personal_graph.install()

    class Response:
        content = '未提供'
        tool_calls = []

    workflow = SimpleNamespace(target=None, settings=SimpleNamespace(model='m'),
                               budget=SimpleNamespace(snapshot=lambda: {}),
                               model=lambda state, key, messages, choice='auto', **kwargs: Response())
    state = {'query': '2026年北工大硕士研究生招生报名时间', 'messages': [{'role': 'system', 'content': 'x'},
             {'role': 'user', 'content': '2026年北工大硕士研究生招生报名时间'}],
             'tool_names': ['local_search'], 'rounds': 0, 'plan_calls': 0, 'web_enabled': True,
             'web_notice': None, 'searches': 1, 'reads': 0, 'url_map': {'U:' + URL: URL},
             'query_urls': [], 'pending_call': None, 'route': 'plan'}
    with pytest.raises(ModelError) as error:
        rag_graph.Workflow.plan(workflow, state)
    assert error.value.code == 'firecrawl_no_page_read'
