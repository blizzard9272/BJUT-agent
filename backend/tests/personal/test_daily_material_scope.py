"""Acceptance contracts for the unified daily library scope (synthetic, no egress).

The daily deployment used to send only four named documents to the cloud model.
These tests pin the replacement contract: every enabled document of the personal
space may take part in intent, retrieval and generation, while disabled/stale
children, credentials and never-granted history still fail closed.
"""
from datetime import timedelta
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
from agent import grounded_qa as qa
from agent import local_retrieval_graph, query_analysis
from integrations.embedding_client import EmbeddingError
from integrations.llm_client import ModelError
from persistence import asset_store, storage
from persistence import postgres_store
from security import cloud_scope as scope


def policy(**overrides):
    value = {'version': 3, 'material_scope': 'library', 'deployment': 'managed_local',
             'batch_id': 'CLOUD-DAILY-unit', 'target': str(ROOT / 'var' / 'unit.pg.json'),
             'space_id': 'synthetic', 'nonce': 'synthetic', 'policy_revision': 1,
             'data_class': 'explicit_authorized', 'documents': {},
             'purposes': dict.fromkeys(['document', 'query', 'context', 'history'], True),
             'max_calls': 30, 'model': 'deepseek-v4-pro-0813',
             'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1', 'region': 'cn-beijing',
             'input_yuan_per_million': '9', 'output_yuan_per_million': '27',
             'embedding': {'provider': 'bailian', 'model': 'text-embedding-v4', 'dimensions': 1024,
                           'region': 'cn-beijing', 'base_url': 'https://dashscope.aliyuncs.com/api/v1'},
             'batch_limits': {'max_embedding_requests': 16, 'max_embedding_items': 32,
                              'max_embedding_token_upper_bound': 60000, 'max_cost_yuan': '5'}}
    value.update(overrides)
    return value


def test_library_policy_is_a_new_shape_and_old_named_batches_stay_valid(tmp_path):
    value = policy(target=str(tmp_path / 'a.pg.json'))
    scope.validate_policy_shape(value, Path(value['target']), managed=True)

    named = dict(value, material_scope='named')
    with pytest.raises(Exception):
        # A named batch must still say which documents it covers.
        scope.validate_policy_shape(named, Path(named['target']), managed=True)

    unknown = dict(value, material_scope='everything')
    with pytest.raises(Exception):
        scope.validate_policy_shape(unknown, Path(unknown['target']), managed=True)

    legacy = dict(value, version=2, documents={'2': 'a' * 64})
    legacy.pop('material_scope')
    scope.validate_policy_shape(legacy, Path(legacy['target']), managed=True)
    with pytest.raises(Exception):
        # Version 2 keeps its per-document allowlist.
        scope.validate_policy_shape(dict(legacy, material_scope='library'), Path(legacy['target']), managed=True)


def test_dense_candidates_resolves_library_scope_once(monkeypatch):
    from retrieval import cloud_retrieval as retrieval
    documents = {n: {'id': n} for n in range(4)}
    rows = [{'id': n, 'document_id': n} for n in documents]
    calls = []
    monkeypatch.setattr(retrieval, 'load_snapshot', lambda target: ({'checksum': 'snapshot'}, documents, rows, None))
    monkeypatch.setattr(retrieval, 'configuration', lambda target: policy())
    monkeypatch.setattr(retrieval, 'allowed_document_ids', lambda *args, **kwargs: calls.append(1) or {1, 2})
    monkeypatch.setattr(retrieval, 'semantic_scores', lambda query, target, selected, checksum, client: ({row['id']: .8 for row in selected}, {}))
    found, metadata = retrieval.dense_candidates('synthetic', 'db', documents, rows, client=object())
    assert len(calls) == 1
    assert set(found) == {1, 2}


def test_library_scope_admits_enabled_sources_without_per_document_allowlist(monkeypatch):
    rows = [{'id': 1, 'title': '训练营通知', 'body': '正文', 'enabled': True, 'space_id': 'space-a',
             'content_fingerprint': 'changed-since-the-old-batch'},
            {'id': 2, 'title': '停用资料', 'body': '正文', 'enabled': False, 'space_id': 'space-a'},
            {'id': 3, 'title': '外域资料', 'body': '正文', 'enabled': True, 'space_id': 'space-b'},
            {'id': 4, 'title': '过期附件', 'body': '正文', 'enabled': True, 'space_id': 'space-a'}]
    monkeypatch.setattr(storage, 'list_document_scope', lambda target: rows)
    monkeypatch.setattr(asset_store, 'validated_child_ids', lambda target, documents: ({4}, set()))

    def stale_child(target, ident):
        raise ValueError('child_version_missing')

    monkeypatch.setattr(asset_store, 'validate_child', stale_child)
    cfg = dict(policy(), space_id='space-a')
    ids = scope.allowed_document_ids('db', {row['id']: row for row in rows}, cfg=cfg)
    assert ids == {1}
    # The same rule is what the payload gate sees before any egress.
    named = dict(cfg, version=2, material_scope='named', documents={'1': 'a' * 64})
    assert scope.allowed_document_ids('db', {row['id']: row for row in rows}, cfg=named) == set()


def test_library_payload_allows_enabled_text_and_still_blocks_credentials(monkeypatch):
    rows = [{'id': 1, 'title': '关于举办辅导员训练营的通知', 'body': '训练营正文：面向全校辅导员，报名截止另行通知。',
             'enabled': True, 'space_id': 'space-a'},
            {'id': 2, 'title': '停用资料', 'body': '停用资料的正文段落不可外发。', 'enabled': False, 'space_id': 'space-a'}]
    monkeypatch.setattr(storage, 'list_document_scope', lambda target: rows)
    monkeypatch.setattr(asset_store, 'child_document_ids', lambda target: set())
    monkeypatch.setattr(scope, 'configuration', lambda target: dict(policy(), space_id='space-a'))

    def no_key(target):
        raise ModelError('cloud_scope_denied')

    monkeypatch.setattr(scope, 'settings', no_key)
    from security import cloud_embedding
    monkeypatch.setattr(cloud_embedding, 'require_authorization', lambda target: None)
    scope.validate_payload('db', [{'role': 'user', 'content': '近期有哪些辅导员可以参加的比赛'}])
    scope.validate_payload('db', [{'role': 'user', 'content': rows[0]['body']}])
    with pytest.raises(ModelError) as error:
        scope.validate_payload('db', [{'role': 'user', 'content': rows[1]['body'][:12]}])
    assert error.value.code == 'cloud_material_denied'
    with pytest.raises(ModelError) as error:
        scope.validate_payload('db', [{'role': 'user', 'content': 'key=sk-' + 'a' * 32}])
    assert error.value.code == 'cloud_material_denied'


class _Result:
    def __init__(self, row=None, rows=None, scalar=None):
        self._row, self._rows, self._scalar = row, rows or [], scalar

    def first(self):
        return self._row

    def one(self):
        return self._row

    def all(self):
        return self._rows

    def scalar_one(self):
        return self._scalar


class _Conn:
    def __init__(self, script, log):
        self.script, self.log = script, log

    def exec_driver_sql(self, sql, parameters=None):
        self.log.append((' '.join(sql.split()), parameters))
        for fragment, result in self.script:
            if fragment in sql:
                return result
        return _Result()

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False


class _Engine:
    def __init__(self, script, log):
        self.script, self.log = script, log

    def begin(self):
        return _Conn(self.script, self.log)


def _adopt(monkeypatch, purposes_history, previous, answered=None, local_calls=0):
    log = []
    script = [('FROM cloud_batch_authorizations', _Result(row=('fp', True, 7))),
              ('SELECT thread_id FROM p2_requests', _Result(row=('thread-1',))),
              ('LEFT JOIN cloud_request_grants', _Result(rows=previous))]
    if answered is not None:
        script += [('public.p2_attempts', _Result(row=('p2_attempts',))),
                   ('WHERE r.request_id = ANY', _Result(rows=answered)),
                   ('public.p32_local_calls', _Result(row=('p32_local_calls',))),
                   ('FROM p32_local_calls', _Result(scalar=local_calls))]
    script.append(('SELECT policy_hash,authorization_epoch FROM cloud_request_grants', _Result()))
    purposes = dict.fromkeys(['document', 'query', 'context'], True)
    purposes['history'] = purposes_history
    monkeypatch.setattr(scope, 'configuration', lambda target: dict(policy(), purposes=purposes))
    monkeypatch.setattr(postgres_store, 'engine_for', lambda target: _Engine(script, log))
    from security import cloud_embedding
    monkeypatch.setattr(cloud_embedding, 'require_authorization', lambda target: None)
    monkeypatch.setattr(cloud_embedding, 'authorization_hash', lambda cfg: 'fp')
    return log, scope.check_request('db', 'request-1')


def test_old_batch_history_is_adopted_and_reported(monkeypatch):
    log, result = _adopt(monkeypatch, True, [('old-1', 'old-hash', 3), ('same', 'fp', 7)])
    assert result == {'history_adopted': 1, 'history_refused': 0}
    updates = [entry for entry in log if entry[0].startswith('UPDATE cloud_request_grants')]
    assert updates and updates[0][1] == ('fp', 7, ['old-1'])
    assert any(entry[0].startswith('INSERT INTO cloud_request_grants') for entry in log)


def test_denied_question_is_skipped_and_the_thread_continues(monkeypatch):
    # The real b9f24a5684d541a59d45258e4e27cabd shape: scope refused it before any
    # provider call, so it carries no grant and no answer, but must not block the
    # next legitimate question in the same thread.
    denied = json.dumps({'status': 'error', 'error_code': 'cloud_material_denied',
                         'message': '当前内容未经本批次外发授权，请求已在发送前拒绝。'})
    log, result = _adopt(monkeypatch, True, [('denied', None, None)],
                         answered=[('denied', 'done', denied, 0)])
    assert result == {'history_adopted': 0, 'history_refused': 1}
    assert not [entry for entry in log if entry[0].startswith('UPDATE cloud_request_grants')]
    assert any(entry[0].startswith('INSERT INTO cloud_request_grants') for entry in log)


def test_turn_that_reached_a_provider_stays_refused(monkeypatch):
    denied = json.dumps({'status': 'error', 'error_code': 'cloud_material_denied'})
    with pytest.raises(ModelError) as error:
        _adopt(monkeypatch, True, [('sent', None, None)], answered=[('sent', 'done', denied, 1)])
    assert error.value.code == 'cloud_history_denied'


def test_turn_with_local_calls_or_sources_stays_refused(monkeypatch):
    refusal = json.dumps({'status': 'error', 'error_code': 'cloud_material_denied'})
    for answered, local_calls in (([('ran', 'done', refusal, 0)], 2),
                                  ([('cited', 'done', json.dumps({'status': 'ok',
                                                                  'sources': [{'document_id': 8}]}), 0)], 0)):
        with pytest.raises(ModelError) as error:
            _adopt(monkeypatch, True, [('x', None, None)], answered=answered,
                   local_calls=local_calls)
        assert error.value.code == 'cloud_history_denied'


@pytest.mark.parametrize('row', [
    ('pending', 'ready', None, 0),
    ('running', 'running', None, 0),
    ('missing', 'done', None, 0),
    ('corrupt', 'done', '{not json', 0),
    ('blank', 'done', 'null', 0),
    ('nothing', 'done', json.dumps({'status': 'error'}), 0),
    ('insufficient', 'done', json.dumps({'status': 'insufficient',
                                         'message': '现有资料不足以下结论。'}), 0),
    ('sent', 'done', json.dumps({'status': 'error', 'error_code': 'cloud_material_denied'}), 1),
    ('model', 'done', json.dumps({'status': 'error', 'error_code': 'cloud_material_denied',
                                  'model_called': 1}), 0),
])
def test_only_confirmed_pre_send_refusal_is_skipped(monkeypatch, row):
    # Unfinished, unreadable, unverifiable or possibly-sent turns must not be
    # promoted into "refused before send": they keep the conservative refusal.
    with pytest.raises(ModelError) as error:
        _adopt(monkeypatch, True, [(row[0], None, None)], answered=[row])
    assert error.value.code == 'cloud_history_denied'


def test_memory_and_gate_share_one_classifier():
    from conversations import conversation_memory as memory
    assert memory.refused('{"status":"error","error_code":"cloud_material_denied"}') is True
    assert memory.refused('{"status":"error","error_code":"cloud_scope_denied"}') is True
    assert memory.refused('{"status":"insufficient","message":"资料不足"}') is False
    assert memory.refused('{"status":"ok","sources":[]}') is False
    assert memory.refused('{"status":"error","error_code":"model_timeout"}') is False
    assert memory.refused('{"status":"error"}') is False
    assert memory.refused('{oops') is False
    assert memory.refused(None) is False


def test_history_refusal_messages_are_user_facing():
    from integrations.llm_client import MESSAGES
    assert '旧授权批次' in MESSAGES['cloud_history_disabled']
    assert '从未获云通道授权' in MESSAGES['cloud_history_denied']


def test_history_is_not_adopted_when_the_batch_disables_it(monkeypatch):
    with pytest.raises(ModelError) as error:
        _adopt(monkeypatch, False, [('old-1', 'old-hash', 3)])
    assert error.value.code == 'cloud_history_disabled'


def test_never_granted_history_stays_refused(monkeypatch):
    with pytest.raises(ModelError) as error:
        _adopt(monkeypatch, True, [('never', None, None)])
    assert error.value.code == 'cloud_history_denied'


def test_missing_embedding_authorization_degrades_to_keyword_retrieval(monkeypatch):
    monkeypatch.setattr(asset_store, 'child_version', lambda target, ident: None)
    calls = []

    def searcher(query, target, **kwargs):
        calls.append(bool(kwargs.get('use_vectors')))
        if kwargs.get('use_vectors'):
            raise EmbeddingError('cloud_batch_authorization_required')
        return {'expanded_reads': {1: {'document_id': 1, 'excerpt': '报名方式：通过小程序报名，面向全校辅导员。',
                                       'content_fingerprint': 'a' * 64, 'locator': '正文字符1—27'}}}

    result = local_retrieval_graph.retrieve_local_task(
        {'task_id': 'a' * 24, 'round_no': 1, 'branch': 'local', 'query': '训练营怎么报名',
         'items': ['报名方式']}, Path('.'), searcher=searcher, use_vectors=True)
    assert calls == [True, False]
    assert result.status == 'hit'
    assert result.detail_code == 'local_embedding_degraded'


def _daily_sources():
    as_of = query_analysis.today()
    end = (as_of + timedelta(days=30)).isoformat()
    past = (as_of - timedelta(days=40)).isoformat()
    docs = {
        8: {'id': 8, 'title': '关于举办2026年辅导员素质能力大赛的通知',
            'body': f'各学院：为提升辅导员素质能力，学校举办辅导员素质能力大赛。参赛对象为全校辅导员。报名截止{end}。地点：学生活动中心。'},
        9: {'id': 9, 'title': '关于举办第十届青年教师教学基本功比赛的通知',
            'body': f'参赛对象：仅限专任教师。报名截止{end}。'},
        10: {'id': 10, 'title': '关于举办2026年辅导员素质能力大赛（春季）的通知',
             'body': f'面向全校辅导员，报名截止{past}。'},
    }
    rows = [{'id': ident, 'document_id': ident, 'body': doc['body']} for ident, doc in docs.items()]
    return docs, rows


def test_titleless_question_discovers_the_matching_notice():
    docs, rows = _daily_sources()
    selected, meta = qa.rank_documents('近期有哪些辅导员可以参加的比赛', docs, rows)
    assert 8 in [row[3]['id'] for row in selected]
    assert 9 not in [row[3]['id'] for row in selected]
    assert {'document_id': 9, 'reason': 'audience_excluded'} in meta['rejected_candidates']


def test_paraphrased_need_recalls_the_same_notice():
    docs, rows = _daily_sources()
    for question in ('最近学校有什么辅导员能报名的竞赛',
                     '有没有面向辅导员的素质能力大赛'):
        selected, _ = qa.rank_documents(question, docs, rows)
        assert 8 in [row[3]['id'] for row in selected], question


def test_ended_activity_is_reported_instead_of_silently_dropped():
    docs, rows = _daily_sources()
    selected, meta = qa.rank_documents('近期有哪些辅导员可以参加的比赛', docs, rows)
    assert 10 not in [row[3]['id'] for row in selected]
    assert [item['document_id'] for item in meta['expired_candidates']] == [10]
    assert {'document_id': 10, 'reason': 'registration_ended'} in meta['rejected_candidates']


def test_full_title_still_selects_the_named_document():
    docs, rows = _daily_sources()
    title = '《关于举办2026年辅导员素质能力大赛的通知》'
    assert qa.explicit_document_ids(f'查看{title}的报名时间', docs) == [8]
    selected, _ = qa.rank_documents(f'{title}的报名截止时间是什么', docs, rows)
    assert [row[3]['id'] for row in selected] and selected[0][3]['id'] == 8


def test_old_evidence_fails_after_the_source_version_changes(monkeypatch):
    from agent import cloud_intent
    stale = {'source_kind': 'local_document', 'source_identity': 'document:8',
             'version_or_url': 'content:' + 'a' * 64 + ';status:3',
             'locator': '正文字符1—20', 'excerpt': '参训对象：全校辅导员。',
             'covered_items': ['参训对象'], 'fingerprint': 'a' * 64}
    monkeypatch.setattr('retrieval.search.load_snapshot',
                        lambda target: ({}, {8: {'content_fingerprint': 'b' * 64, 'status_revision': 4}}, [], []))
    with pytest.raises(ValueError) as error:
        cloud_intent.validate_evidence_version(stale, 'db')
    assert 'local_evidence_version_changed' in str(error.value)
    # The same identity validates again once the record matches the live version.
    current = dict(stale, version_or_url='content:' + 'b' * 64 + ';status:4', fingerprint='b' * 64)
    cloud_intent.validate_evidence_version(current, 'db')


def test_unparsed_attachment_is_reported_as_unavailable_not_quoted(monkeypatch):
    from agent import cloud_intent
    monkeypatch.setattr(asset_store, 'child_version', lambda target, ident: None)
    record = {'source_kind': 'attachment', 'source_identity': 'asset:9;document:8',
              'version_or_url': 'asset-version:1;sha256:' + 'a' * 64,
              'locator': '正文字符1—10', 'excerpt': '未解析原件的占位文本',
              'covered_items': ['参训对象'], 'fingerprint': 'a' * 64}
    with pytest.raises(ValueError) as error:
        cloud_intent.validate_evidence_version(record, 'db')
    assert 'attachment_version_missing' in str(error.value)


def test_unrelated_question_returns_no_candidates():
    docs = {1: {'id': 1, 'title': '关于举办2026年辅导员素质能力大赛的通知',
                'body': '参赛对象：全校辅导员。地点：学生活动中心。'}}
    rows = [{'id': 1, 'document_id': 1, 'body': docs[1]['body']}]
    selected, meta = qa.rank_documents('火星探测器什么时候发射', docs, rows)
    assert selected == [] and meta['selected'] == []
