"""Step-one candidate graph: one intent call, deterministic routing contracts."""
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import json
from contextlib import contextmanager
import importlib.util

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from agent import cloud_intent, grounded_qa, rag_graph, personal_graph
from conversations import conversation_memory
from ingestion.file_import import FileImportService
from ingestion.file_update import FileUpdateService
from integrations.llm_client import ModelError
from integrations.rag_langchain import SearchArguments
from persistence.storage import init_db


def discussion(*titles):
    items = [{'key': f'd{index}', 'document_id': index, 'title': title, 'available': True}
             for index, title in enumerate(titles, 1)]
    return {'state': {**conversation_memory.empty_state(),
                      'topic_query': titles[0] if titles else '',
                      'items': items, 'focus_keys': [items[0]['key']] if len(items) == 1 else []}}


def output(**updates):
    value = {'is_followup': False, 'needs_clarification': False,
             'clarification_question': '', 'query_object': '青桐机器人竞赛',
             'asked_items': ['报名时间'], 'rewritten_query': '青桐机器人竞赛什么时候报名？',
             'answer_mode': 'evidence', 'suggested_branches': ['local'],
             'relation': 'new', 'focus_keys': []}
    value.update(updates)
    return value


@pytest.mark.parametrize('query_type', ['discovery', 'overview', 'fact'])
def test_intent_question_type_survives_metadata_and_dispatch(query_type):
    question = '青桐机器人竞赛有哪些相关通知？'
    value = cloud_intent.validate_output(question, discussion(), output(
        query_type=query_type, rewritten_query=question))
    metadata = cloud_intent.metadata(value, [])
    restored = rag_graph.intent_from_metadata(metadata)
    assert metadata['query_type'] == restored.query_type == query_type
    assert cloud_intent.task_seeds('f' * 32, restored)[0].items == value.asked_items


def test_history_identifier_cannot_become_a_retrieval_item():
    question = '《青桐机器人竞赛》的主要内容是什么？'
    value = cloud_intent.validate_output(question, discussion('青桐机器人竞赛'), output(
        query_type='overview', query_object='青桐机器人竞赛', asked_items=['d1'],
        rewritten_query=question))
    restored = rag_graph.intent_from_metadata(cloud_intent.metadata(value, []))
    tasks = cloud_intent.task_seeds('e' * 32, restored)
    assert restored.query_type == 'overview'
    assert tasks[0].items == [question]
    from agent.local_retrieval_graph import item_status
    assert item_status(tasks[0].items[0], '青桐机器人竞赛面向全体本科生，采用线上报名。') != 'missing'


def test_identifier_normalization_preserves_real_factual_items():
    question = '这个比赛什么时候举办，怎么报名？'
    value = cloud_intent.validate_output(question, discussion('青桐机器人竞赛'), output(
        is_followup=True, relation='followup', asked_items=['d1', '举办时间', '报名方式'],
        focus_keys=['d1'], rewritten_query='青桐机器人竞赛什么时候举办，怎么报名？'))
    assert value.asked_items == [question, '举办时间', '报名方式']


def test_multifacet_singular_followup_keeps_server_owned_source():
    title = '关于举办青桐辅导员能力提升训练营的通知'
    state = discussion(title, '另一项机器人训练营')['state']
    state['focus_keys'] = ['d1']
    question = '这个训练营面向哪些人，什么时候举办，需要怎么参加？'
    value = cloud_intent.IntentOutput.model_validate(output(
        is_followup=True, relation='followup', query_object='青桐辅导员能力提升训练营',
        asked_items=['参加对象', '举办时间', '参加方式'], rewritten_query=question))
    resolution = cloud_intent.resolution_for(question, state, value)
    assert resolution['focus_keys'] == ['d1']
    assert f'《{title}》' in resolution['query']
    tasks = cloud_intent.task_seeds('a'*32, cloud_intent.reconciled(value, resolution))
    assert f'《{title}》' in tasks[0].query
    assert '另一项' not in tasks[0].query


def test_singular_followup_never_binds_an_ambiguous_subject():
    state = discussion('青桐训练营甲', '青桐训练营乙')['state']
    question = '这个训练营什么时候举办？'
    value = cloud_intent.IntentOutput.model_validate(output(
        is_followup=True, relation='followup', query_object='青桐训练营',
        rewritten_query=question))
    resolution = cloud_intent.resolution_for(question, state, value)
    assert resolution['relation'] == 'clarify'


def test_candidate_has_explicit_intent_node_and_legacy_graph_does_not():
    budget = SimpleNamespace(snapshot=lambda: {'model_requests': 0})
    flow = rag_graph.Workflow(Path('synthetic.db'), budget, SimpleNamespace(model='synthetic'))
    candidate = flow.build_candidate(InMemorySaver()).get_graph()
    retrieval_v2 = flow.build(InMemorySaver(), cloud_intent.RETRIEVAL_GRAPH_VERSION).get_graph()
    intent_v1 = flow.build(InMemorySaver(), cloud_intent.INTENT_GRAPH_VERSION).get_graph()
    legacy = flow.build_legacy(InMemorySaver()).get_graph()
    assert 'intent' in candidate.nodes and 'prepare_dispatch' in candidate.nodes
    assert 'semantic_review' in candidate.nodes and 'candidate_correct' in candidate.nodes
    assert 'prepare_dispatch' in retrieval_v2.nodes and 'semantic_review' not in retrieval_v2.nodes
    assert 'intent' in intent_v1.nodes and 'prepare_dispatch' not in intent_v1.nodes
    assert 'intent' not in legacy.nodes


def test_receipt_shape_is_rejected_and_complete_contract_reaches_prepare_dispatch():
    expected_fields = set(cloud_intent.IntentOutput.model_fields)
    for field in expected_fields:
        assert f'"{field}"' in cloud_intent.INTENT_PROMPT
    for enum_value in ('knowledge', 'evidence', 'local', 'web', 'new', 'followup', 'clarify'):
        assert f'"{enum_value}"' in cloud_intent.INTENT_PROMPT
    assert 'clarification_question必须为""' in cloud_intent.INTENT_PROMPT
    assert 'focus_keys必须为[]' in cloud_intent.INTENT_PROMPT

    # Sanitized field shape from request 1b1b05b336e347afb7f44e9048065c8f.
    receipt_shape = {
        'answer_mode': 'evidence', 'focus_keys': [], 'pending_clarification': False,
        'relation': 'new', 'rewritten_query': '北工大主页标题是什么？',
        'suggested_branches': ['web'],
    }
    assert set(receipt_shape) == {
        'answer_mode', 'focus_keys', 'pending_clarification', 'relation',
        'rewritten_query', 'suggested_branches'}
    with pytest.raises(ValidationError) as rejected:
        cloud_intent.IntentOutput.model_validate(receipt_shape)
    assert {item['type'] for item in rejected.value.errors()} == {'missing', 'extra_forbidden'}

    complete = output(
        query_object='北京工业大学主页', asked_items=['主页标题'],
        rewritten_query='北工大主页标题是什么？', suggested_branches=['web'])
    missing = dict(complete)
    missing.pop('query_object')
    with pytest.raises(ValidationError) as missing_rejected:
        cloud_intent.IntentOutput.model_validate(missing)
    assert {item['type'] for item in missing_rejected.value.errors()} == {'missing'}
    with pytest.raises(ValidationError) as extra_rejected:
        cloud_intent.IntentOutput.model_validate({**complete, 'pending_clarification': False})
    assert {item['type'] for item in extra_rejected.value.errors()} == {'extra_forbidden'}

    value = cloud_intent.validate_output('北工大主页标题是什么？', discussion(), complete)
    state = {
        'intent': cloud_intent.metadata(value, []), 'request_id': 'f' * 32,
        'retrieval_batch_no': 0, 'retrieval_tasks': [], 'web_enabled': True,
        'explicit_web': True, 'query_urls': [], 'merged_evidence': [],
        'screening_history': [], 'deadline': 4_000_000_000,
    }
    flow = rag_graph.Workflow(Path('synthetic.db'), SimpleNamespace(snapshot=lambda: {}),
                              SimpleNamespace(model='synthetic'))
    flow.prepare_dispatch(state)
    assert state['retrieval_batch_no'] == 1
    assert [task['branch'] for task in state['retrieval_tasks']] == ['local', 'web']
    assert state['batch_expected_task_ids']


def test_first_question_preserves_wording_and_seeds_existing_local_chain():
    question = '青桐机器人竞赛什么时候报名？'
    value = cloud_intent.validate_output(question, discussion(), output(
        is_followup=True, relation='followup', rewritten_query='它什么时候报名？'))
    tasks = cloud_intent.task_seeds('a' * 32, value)
    assert value.relation == 'new' and not value.is_followup and value.rewritten_query == question
    assert len(tasks) == 1 and tasks[0].branch == 'local'
    assert tasks[0].query == question and tasks[0].items == ['报名时间']


def test_pronoun_followup_uses_bounded_focus_and_rewritten_query():
    context = discussion('青桐机器人竞赛报名通知')
    value = cloud_intent.validate_output('它什么时候截止？', context, output(
        is_followup=True, relation='followup', focus_keys=['d1'],
        query_object='青桐机器人竞赛报名通知', asked_items=['截止时间'],
        rewritten_query='《青桐机器人竞赛报名通知》的报名截止时间是什么时候？'))
    resolution = conversation_memory.enforce('它什么时候截止？', context['state'],
                                              cloud_intent.as_resolution(value))
    task = cloud_intent.task_seeds('b' * 32, value)[0]
    assert resolution['relation'] == 'followup' and resolution['focus_keys'] == ['d1']
    assert '青桐机器人竞赛报名通知' in resolution['query']
    assert task.query == value.rewritten_query and task.items == ['截止时间']


def test_explicit_new_object_and_year_override_wrong_historic_focus():
    question = '2027年晨曦奖学金如何申请？'
    value = cloud_intent.validate_output(question, discussion('青桐机器人竞赛报名通知'), output(
        is_followup=True, relation='followup', focus_keys=['d1'],
        query_object='青桐机器人竞赛', asked_items=['申请流程'],
        rewritten_query='青桐机器人竞赛如何申请？'))
    assert not value.is_followup and value.relation == 'new' and value.focus_keys == []
    assert value.query_object == '晨曦奖学金' and value.rewritten_query == question
    assert '2027' in value.rewritten_query


def test_ambiguity_has_no_task_and_plan_returns_clarification_without_retrieval(monkeypatch):
    value = cloud_intent.validate_output('它怎么申请？', discussion('甲事项', '乙事项'), output(
        is_followup=True, needs_clarification=True, relation='clarify', focus_keys=[],
        clarification_question='你指的是甲事项还是乙事项？', query_object='',
        asked_items=['申请方式'], rewritten_query='', suggested_branches=[]))
    assert cloud_intent.task_seeds('c' * 32, value) == []

    personal_graph.install()
    monkeypatch.setattr('documents.asset_boundary.guarded_result', lambda *args: None)
    monkeypatch.setattr('agent.rag_agent._result', lambda *args, **kwargs: {'agent': {}, 'retrieval': {}})
    fake = SimpleNamespace(settings=SimpleNamespace(model='synthetic'),
                           budget=SimpleNamespace(snapshot=lambda: {}))
    state = {'conversation_clarification': value.clarification_question,
             'query': '它怎么申请？', 'model_calls': 1, 'usage_total': {},
             'graph_version': cloud_intent.GRAPH_VERSION, 'tool_names': [],
             'retrieval_tasks': [], 'rounds': 0}
    rag_graph.Workflow.plan(fake, state)
    assert state['route'] == 'success'
    assert state['result']['agent']['needs_clarification'] is True
    assert 'pending_call' not in state


def test_new_topic_can_still_require_year_clarification_and_never_retrieve(monkeypatch):
    question = '北工大硕士研究生网上报名时间是什么时候？'
    value = cloud_intent.validate_output(question, discussion(), output(
        needs_clarification=True, relation='clarify',
        clarification_question='请问你要查询哪个招生年份？',
        query_object='北工大硕士研究生网上报名', asked_items=['网上报名时间'],
        rewritten_query='', suggested_branches=[]))
    resolution = cloud_intent.resolution_for(question, discussion()['state'], value)
    assert resolution['relation'] == 'clarify'
    assert resolution['clarification'] == '请问你要查询哪个招生年份？'
    assert cloud_intent.task_seeds('7' * 32, cloud_intent.reconciled(value, resolution)) == []
    personal_graph.install()
    monkeypatch.setattr('documents.asset_boundary.guarded_result', lambda *args: None)
    monkeypatch.setattr('agent.rag_agent._result', lambda *args, **kwargs: {'agent': {}, 'retrieval': {}})
    state = {'conversation_clarification': resolution['clarification'], 'query': question,
             'model_calls': 1, 'usage_total': {}, 'graph_version': cloud_intent.GRAPH_VERSION,
             'tool_names': [], 'retrieval_tasks': [], 'rounds': 0}
    rag_graph.Workflow.plan(SimpleNamespace(settings=SimpleNamespace(model='synthetic'),
        budget=SimpleNamespace(snapshot=lambda: {})), state)
    assert state['route'] == 'success' and 'pending_call' not in state


def test_legal_581_character_question_reaches_task_and_tool_contract():
    prefix = '2027年北工大硕士研究生网上报名时间和现场确认材料分别是什么？'
    question = prefix + '请保留明确对象、年份和两个待核实事项。' * 26
    assert 500 < len(question) <= 1000
    value = cloud_intent.validate_output(question, discussion(), output(
        query_object='北工大硕士研究生网上报名',
        asked_items=['网上报名时间', '现场确认材料'], rewritten_query=question))
    task = cloud_intent.task_seeds('8' * 32, value)[0]
    assert task.query == question
    assert SearchArguments(query=task.query).query == question


def test_compound_items_are_consumed_by_section_selection_and_coverage(monkeypatch):
    document = {'id': 1, 'title': '合成招生安排',
                'body': '网上报名时间为九月。\n现场确认材料包括申请表。', 'enabled': True}
    row = {'id': 1, 'document_id': 1, 'body': document['body'], 'page_number': None}
    monkeypatch.setattr('retrieval.search.load_snapshot', lambda target: (None, {1: document}, [row], None))
    monkeypatch.setattr('retrieval.search.make_hit', lambda row, doc, score, target: {
        'document_id': 1, 'title': doc['title'], 'chunk_id': 1, 'locator': '正文',
        'excerpt': doc['body'], 'content_fingerprint': 'a' * 64})
    monkeypatch.setattr('integrations.local_model.evidence_allowed', lambda *args: True)
    monkeypatch.setattr('security.cloud_scope.configuration', lambda target: {})
    monkeypatch.setattr('persistence.asset_store.filter_documents', lambda target, docs: docs)
    monkeypatch.setattr('persistence.asset_store.related_ids', lambda target, ids: ids)
    monkeypatch.setattr('persistence.asset_store.requested_ids', lambda target, query: [])
    monkeypatch.setattr(grounded_qa, 'rank_documents', lambda *args, **kwargs: (
        [(1.0, 1.0, 1.0, document, row)], {'selected': [1], 'bounded': False}))
    monkeypatch.setattr('agent.section_read.read_best_candidate', lambda *args: {
        'title': document['title'], 'document_id': 1, 'complete': True})
    monkeypatch.setattr('agent.section_read.validate_read', lambda *args: None)
    monkeypatch.setattr('documents.pdf_documents.document_pages', lambda document: [])
    seen = []
    def select(body, query):
        seen.append(query)
        return [(body, 'whole_document', True)]
    monkeypatch.setattr(grounded_qa, 'select_sections', select)

    result = grounded_qa.search_and_read('请核对合成招生安排', Path('synthetic.db'),
        required_items=['网上报名时间', '现场确认材料'])
    read = next(iter(result['expanded_reads'].values()))
    assert all(item in seen[0] for item in ['网上报名时间', '现场确认材料'])
    assert read['asked_item_coverage'] == [
        {'key': '网上报名时间', 'covered': True}, {'key': '现场确认材料', 'covered': True}]


def test_intent_result_drives_search_arguments_and_skips_old_planner(monkeypatch):
    personal_graph.install()
    monkeypatch.setattr('documents.asset_boundary.guarded_result', lambda *args: None)
    fake = SimpleNamespace(model=lambda *args, **kwargs: pytest.fail('old planner must not run'))
    task = cloud_intent.RetrievalTask(task_id='d' * 24, round_no=1, branch='local',
                                      query='《青桐机器人竞赛》的截止时间是什么时候？', items=['截止时间'])
    state = {'graph_version': cloud_intent.GRAPH_VERSION, 'tool_names': [],
             'retrieval_tasks': [task.model_dump()], 'intent': {'query_object': '青桐机器人竞赛'},
             'rounds': 0, 'conversation_clarification': ''}
    rag_graph.Workflow.plan(fake, state)
    assert state['route'] == 'tools'
    assert state['pending_call']['name'] == 'local_search'
    assert state['pending_call']['args'] == {
        'query': task.query, 'target_title': '青桐机器人竞赛', 'question_intent': '截止时间'}


def test_candidate_keeps_user_supplied_official_url_direct_read_before_local_task(monkeypatch):
    personal_graph.install()
    monkeypatch.setattr('documents.asset_boundary.guarded_result', lambda *args: None)
    fake = SimpleNamespace(model=lambda *args, **kwargs: pytest.fail('direct URL must not replan'))
    url = 'https://www.bjut.edu.cn/example.htm'
    task = cloud_intent.RetrievalTask(task_id='9' * 24, round_no=1, branch='local',
                                      query='请核对指定官网通知', items=['报名时间'])
    state = {'graph_version': cloud_intent.GRAPH_VERSION, 'tool_names': [],
             'retrieval_tasks': [task.model_dump()], 'intent': {'query_object': '官网通知'},
             'rounds': 0, 'conversation_clarification': '', 'web_enabled': True,
             'query_urls': [url]}
    rag_graph.Workflow.plan(fake, state)
    assert state['route'] == 'tools'
    assert state['pending_call']['name'] == 'read_url'
    assert state['pending_call']['args'] == {'url': url}


def test_same_request_intent_is_called_once_and_saved_resolution_replays(monkeypatch):
    personal_graph.install()
    prepared = {'original': '青桐机器人竞赛什么时候报名？', 'payload': discussion(),
                'topic': conversation_memory.empty_state(), 'cleaned': '青桐机器人竞赛什么时候报名？'}
    monkeypatch.setattr(conversation_memory, 'prepare_resolution_input', lambda *args: prepared)
    monkeypatch.setattr('security.cloud_scope.configuration', lambda target: {'version': 1})
    preflights = []
    monkeypatch.setattr('security.cloud_scope.validate_payload',
                        lambda target, messages: preflights.append(
                            [sorted(message) for message in messages]))
    applied = []
    def resolve(*args, **kwargs):
        applied.append(kwargs)
    monkeypatch.setattr(conversation_memory, 'resolve', resolve)

    calls = []
    fake = SimpleNamespace(target=Path('synthetic.db'))
    fake.model = lambda *args, **kwargs: (calls.append(args[1]) or AIMessage(content=json.dumps(output(), ensure_ascii=False)))
    state = {'request_id': 'e' * 32, 'intent_calls': 0}
    token = conversation_memory.current_turn.set({'request_id': state['request_id'], 'resolution': None})
    try:
        rag_graph.Workflow.intent(fake, state)
    finally:
        conversation_memory.current_turn.reset(token)
    assert calls == ['intent'] and state['intent_calls'] == 1
    assert preflights == [[['content', 'role'], ['content', 'role']]]
    assert applied[0]['proposal']['query'] == '青桐机器人竞赛什么时候报名？'

    saved_meta = applied[0]['intent_metadata']
    saved = {**applied[0]['proposal'], 'cloud_intent': saved_meta}
    replay_state = {'request_id': state['request_id'], 'intent_calls': 0}
    token = conversation_memory.current_turn.set({'request_id': state['request_id'], 'resolution': saved})
    try:
        rag_graph.Workflow.intent(fake, replay_state)
    finally:
        conversation_memory.current_turn.reset(token)
    assert calls == ['intent'] and replay_state['intent_calls'] == 0
    assert len(preflights) == 1


def test_completed_candidate_request_replays_before_graph_or_model(monkeypatch):
    query = '青桐机器人竞赛什么时候报名？'
    completed = {'status': 'insufficient', 'message': '合成完成结果', 'paragraphs': [],
                 'sources': [], 'unknowns': [], 'retrieval': {'hits': []},
                 'agent': {'model_requests': 1}}

    class FakeStore:
        def __init__(self, target):
            self.target = target

        def get(self, request_id, thread_id):
            return {'query': query, 'status': 'done', 'result_json': json.dumps(completed),
                    'input_json': json.dumps({'graph_version': cloud_intent.GRAPH_VERSION})}

        @contextmanager
        def lock(self, thread_id):
            yield

    monkeypatch.setattr(rag_graph, 'is_postgres', lambda target: True)
    monkeypatch.setattr(rag_graph, 'Store', FakeStore)
    monkeypatch.setattr(rag_graph, 'assert_ready', lambda target: None)
    monkeypatch.setattr(rag_graph, 'validate_sources', lambda *args, **kwargs: None)
    monkeypatch.setattr('integrations.local_model.route', lambda target: {'generation_mode': 'cloud'})
    monkeypatch.setattr('integrations.local_model.settings_for', lambda target: SimpleNamespace(model='synthetic'))
    monkeypatch.setattr('integrations.local_model.require_model', lambda target: None)
    monkeypatch.setattr('agent.rag_agent.RagBudget', lambda target: SimpleNamespace(snapshot=lambda: {}))
    monkeypatch.setattr(rag_graph.Workflow, 'build_candidate',
                        lambda *args, **kwargs: pytest.fail('completed replay must not build the graph'))

    result = rag_graph._ask(query, Path('synthetic.db'), [], request_id='1' * 32,
                            thread_id='2' * 32, explicit_retry=False,
                            graph_version=cloud_intent.GRAPH_VERSION)
    assert result['agent']['reused_completed'] is True


def test_branch_and_evidence_contracts_are_fixed_for_step_two():
    evidence = cloud_intent.EvidenceRecord(
        source_kind='public_web', source_identity='北京工业大学官网',
        version_or_url='https://www.bjut.edu.cn/example.htm', locator='正文第2段',
        excerpt='合成公开资料摘录', covered_items=['报名时间'])
    result = cloud_intent.BranchResult(task_id='f' * 24, status='hit', evidence=[evidence])
    assert result.status == 'hit' and result.evidence[0].covered_items == ['报名时间']
    with pytest.raises(ValueError):
        cloud_intent.BranchResult(task_id='f' * 24, status='partial', evidence=[])


def _run_parent_candidate(monkeypatch, branch_results, *, asked_items):
    calls = {'answer': 0, 'branches': [], 'web_contexts': []}
    budget = SimpleNamespace(snapshot=lambda: {'model_requests': 0})
    flow = rag_graph.Workflow(Path('synthetic.db'), budget, SimpleNamespace(model='synthetic'))
    flow.scope = lambda state: None

    def intent(state):
        value = cloud_intent.IntentOutput.model_validate(output(
            asked_items=asked_items, suggested_branches=['local', 'web']))
        state['intent'] = cloud_intent.metadata(value, cloud_intent.task_seeds(
            state['request_id'], value))
    flow.intent = intent

    monkeypatch.setattr(cloud_intent, 'validate_evidence_version', lambda *args: None)
    def local_supplier(task, target):
        calls['branches'].append(task.branch)
        return cloud_intent.BranchResult.model_validate(branch_results[task.branch]).model_copy(
            update={'task_id': task.task_id})

    def web_supplier(task, target, budget, screening_context=None):
        calls['branches'].append(task.branch)
        calls['web_contexts'].append(screening_context)
        return cloud_intent.BranchResult.model_validate(branch_results[task.branch]).model_copy(
            update={'task_id': task.task_id})

    monkeypatch.setattr('agent.local_retrieval_graph.run_local_retrieval', local_supplier)
    monkeypatch.setattr('agent.web_retrieval_graph.retrieve_web_task', web_supplier)

    def answer(state):
        calls['answer'] += 1
        state['result'] = {'status': 'ok' if state['merged_evidence'] else 'insufficient',
                           'sources': state['merged_evidence'], 'agent': {}}
    flow.candidate_answer = answer
    flow.candidate_validate = lambda state: None
    graph = flow.build_candidate(InMemorySaver())
    state = rag_graph.new_state('请核对招生安排', [], '1' * 32, '2' * 32,
                                4_000_000_000, web=True,
                                graph_version=cloud_intent.GRAPH_VERSION)
    final = graph.invoke({'data': state}, {'configurable': {'thread_id': 'short-test'}})
    return final['data'], calls


def test_send_fanout_joins_two_branches_before_one_answer(monkeypatch):
    local = cloud_intent.EvidenceRecord(
        source_kind='local_document', source_identity='document:1',
        version_or_url='content:local;status:0', locator='正文字符1—20',
        excerpt='网上报名时间为10月1日。', covered_items=['报名时间'],
        fingerprint='a' * 64)
    web = cloud_intent.EvidenceRecord(
        source_kind='public_web', source_identity='北工大官网招生通知',
        version_or_url='https://www.bjut.edu.cn/notice.htm', locator='规范化网页正文字符[0,20)',
        excerpt='初试时间为12月20日。', covered_items=['初试时间'],
        fingerprint='b' * 64)
    data, calls = _run_parent_candidate(monkeypatch, {
        'local': cloud_intent.BranchResult(task_id='0' * 24, status='hit', evidence=[local]),
        'web': cloud_intent.BranchResult(task_id='0' * 24, status='hit', evidence=[web]),
    }, asked_items=['报名时间', '初试时间'])
    assert calls['answer'] == 1, (data.get('fail'), data.get('trace'), data.get('branch_results'))
    assert sorted(calls['branches']) == ['local', 'web'], (data, calls)
    assert calls['web_contexts'] == [{
        'prior_user_messages': [],
        'private_fragments': [],
        'confirmed_empty': True,
    }]
    assert len(data['merged_evidence']) == 2
    assert data['coverage']['missing'] == []


def test_restricted_branch_keeps_other_branch_evidence(monkeypatch):
    local = cloud_intent.EvidenceRecord(
        source_kind='local_document', source_identity='document:1',
        version_or_url='content:local;status:0', locator='正文字符1—20',
        excerpt='网上报名时间为10月1日。', covered_items=['报名时间'],
        fingerprint='c' * 64)
    data, calls = _run_parent_candidate(monkeypatch, {
        'local': cloud_intent.BranchResult(task_id='0' * 24, status='hit', evidence=[local]),
        'web': cloud_intent.BranchResult(task_id='0' * 24, status='restricted', evidence=[],
                                         detail_code='web_budget_exhausted'),
    }, asked_items=['报名时间'])
    assert calls['answer'] == 1
    assert data['result']['status'] == 'ok', (data, calls)
    assert len(data['merged_evidence']) == 1
    assert {row['status'] for row in data['branch_results']} == {'hit', 'restricted'}


def test_retrieval_worker_receipt_key_binds_supplier_to_parent(monkeypatch):
    observed = {}

    class Store:
        def step(self, request_id, key, payload, deadline, function):
            observed.update(request_id=request_id, key=key, payload=payload, deadline=deadline)
            return function()

    task = cloud_intent.RetrievalTask(
        task_id='d' * 24, round_no=2, branch='local', query='合成问题', items=['时间'])
    result = cloud_intent.BranchResult(task_id=task.task_id, status='no_result', evidence=[],
                                       detail_code='local_no_result')
    monkeypatch.setattr('agent.local_retrieval_graph.run_local_retrieval',
                        lambda value, target: result)
    flow = rag_graph.Workflow(Path('synthetic.db'), SimpleNamespace(), SimpleNamespace(),
                              Store(), request_id='e' * 32)
    update = flow.retrieval_worker({'dispatch_task': task.model_dump(), 'deadline': 123.0,
                                    'screening_context': {'confirmed_empty': True}})
    assert observed == {'request_id': 'e' * 32,
                        'key': 'retrieval:2:' + 'd' * 24,
                        'payload': {'task': task.model_dump()}, 'deadline': 123.0}
    assert update['branch_results'][0]['task_id'] == task.task_id


def test_missing_item_allows_only_one_supplemental_batch(monkeypatch):
    local = cloud_intent.EvidenceRecord(
        source_kind='local_document', source_identity='document:1',
        version_or_url='content:local;status:0', locator='正文字符1—20',
        excerpt='网上报名时间为10月1日。', covered_items=['报名时间'],
        fingerprint='e' * 64)
    data, calls = _run_parent_candidate(monkeypatch, {
        'local': cloud_intent.BranchResult(task_id='0' * 24, status='hit', evidence=[local]),
        'web': cloud_intent.BranchResult(task_id='0' * 24, status='restricted', evidence=[],
                                         detail_code='web_budget_exhausted'),
    }, asked_items=['报名时间', '初试时间'])
    assert calls['answer'] == 1, (data.get('fail'), data.get('trace'), data.get('branch_results'))
    assert calls['branches'].count('local') == 2
    assert calls['branches'].count('web') == 1
    assert data['retrieval_batch_no'] == rag_graph.CANDIDATE_MAX_RETRIEVAL_BATCHES
    assert data['coverage']['missing'] == ['初试时间']


def test_uploaded_file_runs_full_candidate_chain_and_old_version_is_rejected(
        tmp_path, monkeypatch):
    """Keep real file/version/citation checks; only the answer supplier is simulated."""
    target = tmp_path / 'uploaded-file-candidate.sqlite3'
    init_db(target)
    files = FileImportService(target)
    preview = files.preview(
        '合成验收说明.txt',
        '合成上传文件说明。\n\n验收地点为科学楼A101室。'.encode('utf-8'))
    saved = files.confirm(preview['preview_id'])
    document_id = saved['document_id']

    monkeypatch.setattr('agent.local_retrieval_graph._vectors_enabled', lambda _target: False)
    monkeypatch.setattr('integrations.local_model.evidence_allowed', lambda *_args: True)
    monkeypatch.setattr('persistence.portal_store.get_notice', lambda *_args: None)
    personal_graph.install()

    budget = SimpleNamespace(snapshot=lambda: {'model_requests': 0})
    flow = rag_graph.Workflow(target, budget, SimpleNamespace(model='simulated-answer'))
    flow.scope = lambda state: None

    def intent(state):
        value = cloud_intent.IntentOutput.model_validate(output(
            query_object='合成验收说明', asked_items=['验收地点'],
            rewritten_query='合成上传文件的验收地点在哪里？',
            suggested_branches=['local']))
        state['intent'] = cloud_intent.metadata(value, cloud_intent.task_seeds(
            state['request_id'], value))
    flow.intent = intent
    answer_calls = []

    def simulated_answer(state, key, *_args, **_kwargs):
        answer_calls.append(key)
        state['model_calls'] += 1
        return AIMessage(content=json.dumps({
            'paragraphs': [{'text': '验收地点为科学楼A101室。', 'citations': ['E1']}],
            'unknowns': [],
        }, ensure_ascii=False))
    flow.model = simulated_answer

    graph = flow.build_candidate(InMemorySaver())
    state = rag_graph.new_state(
        '合成上传文件的验收地点在哪里？', [], '3' * 32, '4' * 32,
        4_000_000_000, web=False, graph_version=cloud_intent.GRAPH_VERSION)
    final = graph.invoke({'data': state}, {'configurable': {'thread_id': 'uploaded-file'}})['data']

    assert final['result']['status'] == 'ok', (final.get('fail'), final.get('trace'))
    assert answer_calls == ['answer']
    assert final['result']['paragraphs'][0]['source_ids'] == [1]
    source = final['result']['sources'][0]
    assert source['document_id'] == document_id
    assert source['source_kind'] == 'local_document'
    assert source['locator'] and source['excerpt'] in '合成上传文件说明。\n\n验收地点为科学楼A101室。'
    assert source['_candidate_evidence']['version_or_url'].startswith('content:')
    rag_graph.validate_sources([source], target)

    old_evidence = source['_candidate_evidence']
    replacements = FileUpdateService(target)
    changed = replacements.preview(
        document_id, '合成验收说明.txt',
        '合成上传文件说明第二版。\n\n验收地点改为科学楼B202室。'.encode('utf-8'))
    replacements.confirm(changed['preview']['preview_id'])

    with pytest.raises(ValueError, match='local_evidence_version_changed'):
        cloud_intent.validate_evidence_version(old_evidence, target)
    with pytest.raises(ModelError) as rejected:
        rag_graph.validate_sources([source], target)
    assert rejected.value.code == 'sources_changed'


def _run_semantic_tail(answer, *, asked_items, evidence, review=None, correction=None,
                       conflicts=None):
    """Exercise the v3 answer/validate/review/correct tail with a simulated supplier."""
    budget = SimpleNamespace(snapshot=lambda: {'model_requests': 0})
    flow = rag_graph.Workflow(Path('synthetic.db'), budget, SimpleNamespace(model='simulated'))
    state = rag_graph.new_state('请核对合成报名安排', [], '8' * 32, '9' * 32,
                                4_000_000_000, graph_version=cloud_intent.GRAPH_VERSION)
    state.update(merged_evidence=evidence, evidence_conflicts=conflicts or [],
                 coverage={'asked': asked_items, 'covered': asked_items, 'missing': []},
                 retrieval_batch_no=1, branch_results=[])
    responses = {'answer': answer}
    if review is not None:
        responses['semantic_review'] = review
    if correction is not None:
        responses['candidate_correct'] = correction
    calls = []

    def supplier(current, key, *_args, **_kwargs):
        calls.append(key)
        current['model_calls'] += 1
        return AIMessage(content=json.dumps(responses[key], ensure_ascii=False))

    flow.model = supplier
    flow.candidate_answer(state)
    flow.candidate_validate(state)
    if state['candidate_review_route'] == 'semantic_review':
        flow.semantic_review(state)
        if state['semantic_review_route'] == 'candidate_correct':
            flow.candidate_correct(state)
            flow.candidate_validate(state)
    return state, calls


def _web_evidence(key, excerpt, items):
    return {'key': key, 'source_kind': 'public_web', 'source_identity': '合成官网通知'+key,
            'version_or_url': f'https://www.bjut.edu.cn/{key}.htm', 'locator': '正文第1段',
            'page_number': None, 'excerpt': excerpt, 'covered_items': items,
            'fingerprint': key.lower().encode().hex().ljust(64, '0')[:64]}


def test_regular_answer_skips_semantic_review():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, calls = _run_semantic_tail(
        {'paragraphs': [{'text': '报名时间为10月1日。', 'citations': ['E1']}], 'unknowns': []},
        asked_items=['报名时间'], evidence=evidence)
    assert calls == ['answer']
    assert state['candidate_review_route'] == 'success'
    assert state['result']['agent']['candidate']['semantic_review']['triggered'] is False


def test_preregistration_is_not_confused_with_formal_registration_after_review():
    evidence = [_web_evidence(
        'E1', '预报名时间为9月1日至3日；正式报名时间为10月1日至5日。', ['报名时间'])]
    review = {'items': [{'review_id': 1, 'paragraph_index': 0,
                         'conclusion': '正式报名时间为9月1日至3日', 'status': 'contradicted',
                         'reason': '原文将该日期标为预报名', 'citation_keys': ['E1']}],
              'needs_revision': True}
    correction = {'replacements': [{'paragraph_index': 0, 'resolved_review_ids': [1],
                                    'text': '预报名为9月1日至3日；正式报名为10月1日至5日。',
                                    'citations': ['E1']}],
                  'unknowns': [], 'unresolved_review_ids': []}
    state, calls = _run_semantic_tail(
        {'paragraphs': [{'text': '正式报名时间为9月1日至3日。', 'citations': ['E1']}],
         'unknowns': []}, asked_items=['报名时间'], evidence=evidence,
        review=review, correction=correction)
    assert calls == ['answer', 'semantic_review', 'candidate_correct']
    assert '正式报名为10月1日至5日' in state['result']['paragraphs'][0]['text']
    assert state['semantic_review_summary']['correction_calls'] == 1


def test_complex_applicability_omission_is_found_and_corrected():
    evidence = [_web_evidence(
        'E1', '仅限2026级本科生，且须同时完成安全培训后方可报名。', ['报名条件'])]
    review = {'items': [{'review_id': 1, 'paragraph_index': 0,
                         'conclusion': '2026级本科生可以报名', 'status': 'insufficient',
                         'reason': '遗漏须完成安全培训的必要条件', 'citation_keys': ['E1']}],
              'needs_revision': True}
    correction = {'replacements': [{'paragraph_index': 0, 'resolved_review_ids': [1],
                                    'text': '仅限2026级本科生，且须先完成安全培训。',
                                    'citations': ['E1']}],
                  'unknowns': [], 'unresolved_review_ids': []}
    state, _ = _run_semantic_tail(
        {'paragraphs': [{'text': '2026级本科生可以报名。', 'citations': ['E1']}], 'unknowns': []},
        asked_items=['报名条件'], evidence=evidence, review=review, correction=correction)
    assert '完成安全培训' in state['result']['paragraphs'][0]['text']
    assert 'complex_conditions' in state['semantic_review_reasons']


def test_supported_semantic_review_updates_final_model_accounting():
    evidence = [_web_evidence('E1', '仅限2026级本科生报名。', ['报名条件'])]
    review = {'items': [{'review_id': 1, 'paragraph_index': 0,
                         'conclusion': '仅限2026级本科生报名', 'status': 'supported',
                         'reason': '原文直接支持', 'citation_keys': ['E1']}],
              'needs_revision': False}
    state, calls = _run_semantic_tail(
        {'paragraphs': [{'text': '仅限2026级本科生报名。', 'citations': ['E1']}],
         'unknowns': []}, asked_items=['报名条件'], evidence=evidence, review=review)
    assert calls == ['answer', 'semantic_review']
    assert state['result']['agent']['model_requests'] == 2
    assert state['result']['agent']['candidate']['semantic_review']['triggered'] is True


def test_semantic_review_repairs_when_summary_says_no_revision():
    evidence = [
        _web_evidence('E1', '正式报名时间为10月1日至5日。', ['报名时间']),
        _web_evidence('E2', '通知介绍了报名流程，未说明费用。', ['报名费用']),
    ]
    review = {'items': [
        {'review_id': 1, 'paragraph_index': 0, 'conclusion': '正式报名时间为10月1日至5日',
         'status': 'supported', 'reason': '原文直接支持', 'citation_keys': ['E1']},
        {'review_id': 2, 'paragraph_index': 1, 'conclusion': '报名费用为0元',
         'status': 'insufficient', 'reason': '原文未说明费用', 'citation_keys': ['E2']},
    ], 'needs_revision': False}
    correction = {'replacements': [],
                  'unknowns': [], 'unresolved_review_ids': [2]}
    state, calls = _run_semantic_tail(
        {'paragraphs': [
            {'text': '正式报名时间为10月1日至5日。', 'citations': ['E1']},
            {'text': '报名费用为0元。', 'citations': ['E2']}], 'unknowns': []},
        asked_items=['报名时间', '报名费用'], evidence=evidence,
        review=review, correction=correction)
    assert calls == ['answer', 'semantic_review', 'candidate_correct']
    assert state['semantic_review_summary']['needs_revision'] is True
    assert state['semantic_review_summary']['reported_needs_revision'] is False
    assert [paragraph['text'] for paragraph in state['result']['paragraphs']] == [
        '正式报名时间为10月1日至5日。']
    assert any(item.startswith('待核实：报名费用为0元') for item in state['result']['unknowns'])
    assert state['result']['status'] == 'ok'


def test_semantic_review_all_supported_ignores_conflicting_summary():
    evidence = [_web_evidence(
        'E1', '正式报名时间为10月1日至5日，报名费为50元。', ['报名时间', '报名费用'])]
    review = {'items': [
        {'review_id': 1, 'paragraph_index': 0, 'conclusion': '正式报名时间为10月1日至5日',
         'status': 'supported', 'reason': '原文直接支持', 'citation_keys': ['E1']},
        {'review_id': 2, 'paragraph_index': 0, 'conclusion': '报名费为50元',
         'status': 'supported', 'reason': '原文直接支持', 'citation_keys': ['E1']},
    ], 'needs_revision': True}
    state, calls = _run_semantic_tail(
        {'paragraphs': [{'text': '正式报名时间为10月1日至5日，报名费为50元。',
                         'citations': ['E1']}], 'unknowns': []},
        asked_items=['报名时间', '报名费用'], evidence=evidence, review=review)
    assert calls == ['answer', 'semantic_review']
    assert state['semantic_review_summary']['needs_revision'] is False
    assert state['semantic_review_summary']['reported_needs_revision'] is True
    assert state['semantic_review_route'] == 'success'
    assert state['result']['status'] == 'ok'


def test_semantic_review_rejects_citation_outside_cited_paragraph():
    evidence = [_web_evidence('E1', '正式报名时间为10月1日至5日。', ['报名时间'])]
    review = {'items': [{'review_id': 1, 'paragraph_index': 0,
                         'conclusion': '正式报名时间为10月1日至5日', 'status': 'supported',
                         'reason': '原文直接支持', 'citation_keys': ['E9']}],
              'needs_revision': False}
    with pytest.raises(ValueError, match='semantic_review_shape'):
        cloud_intent.validate_semantic_review(
            review, [{'text': '正式报名时间为10月1日至5日。', 'citations': ['E1']}], evidence)


def test_insufficient_conclusion_becomes_unknown_without_dropping_supported_answer():
    evidence = [
        _web_evidence('E1', '正式报名时间为10月1日至5日。', ['报名时间']),
        _web_evidence('E2', '通知介绍了报名流程。', ['报名费用']),
    ]
    review = {'items': [
        {'review_id': 1, 'paragraph_index': 0, 'conclusion': '报名时间为10月1日至5日',
         'status': 'supported', 'reason': '原文直接支持', 'citation_keys': ['E1']},
        {'review_id': 2, 'paragraph_index': 1, 'conclusion': '报名免费',
         'status': 'insufficient', 'reason': '引用原文没有费用信息', 'citation_keys': ['E2']},
    ], 'needs_revision': True}
    correction = {'replacements': [],
                  'unknowns': [], 'unresolved_review_ids': [2]}
    state, _ = _run_semantic_tail(
        {'paragraphs': [
            {'text': '正式报名时间为10月1日至5日。', 'citations': ['E1']},
            {'text': '报名免费。', 'citations': ['E2']}], 'unknowns': []},
        asked_items=['报名时间', '报名费用'], evidence=evidence,
        review=review, correction=correction)
    assert len(state['result']['paragraphs']) == 1
    assert '10月1日至5日' in state['result']['paragraphs'][0]['text']
    assert any(item.startswith('待核实：报名免费') for item in state['result']['unknowns'])
    assert state['result']['status'] == 'ok'


def test_unresolved_rephrased_conclusion_is_removed_by_stable_association():
    evidence = [
        _web_evidence('E1', '正式报名时间为10月1日至5日。', ['报名时间']),
        _web_evidence('E2', '通知介绍了报名流程，未说明费用。', ['报名费用']),
    ]
    review = {'items': [
        {'review_id': 1, 'paragraph_index': 0, 'conclusion': '正式报名时间为10月1日至5日',
         'status': 'supported', 'reason': '原文直接支持', 'citation_keys': ['E1']},
        {'review_id': 2, 'paragraph_index': 1, 'conclusion': '报名费用为0元',
         'status': 'insufficient', 'reason': '原文未说明费用', 'citation_keys': ['E2']},
    ], 'needs_revision': True}
    correction = {'replacements': [
        {'paragraph_index': 1, 'resolved_review_ids': [],
         'text': '本次报名无需缴纳任何费用。', 'citations': ['E2']}],
        'unknowns': [], 'unresolved_review_ids': [2]}
    state, _ = _run_semantic_tail(
        {'paragraphs': [
            {'text': '正式报名时间为10月1日至5日。', 'citations': ['E1']},
            {'text': '报名费用为0元。', 'citations': ['E2']}], 'unknowns': []},
        asked_items=['报名时间', '报名费用'], evidence=evidence,
        review=review, correction=correction)
    texts = [paragraph['text'] for paragraph in state['result']['paragraphs']]
    assert texts == ['正式报名时间为10月1日至5日。']
    assert not any('无需缴纳' in text for text in texts)
    assert any(item.startswith('待核实：报名费用为0元') for item in state['result']['unknowns'])


def test_program_preserves_unquestioned_paragraph_and_original_unknown():
    evidence = [
        _web_evidence('E1', '正式报名时间为10月1日至5日。', ['报名时间']),
        _web_evidence('E2', '报名费为50元。', ['报名费用']),
    ]
    review = {'items': [
        {'review_id': 1, 'paragraph_index': 0, 'conclusion': '正式报名时间为10月1日至5日',
         'status': 'supported', 'reason': '原文直接支持', 'citation_keys': ['E1']},
        {'review_id': 2, 'paragraph_index': 1, 'conclusion': '报名费为30元',
         'status': 'contradicted', 'reason': '原文写明报名费为50元', 'citation_keys': ['E2']},
    ], 'needs_revision': True}
    correction = {'replacements': [
        {'paragraph_index': 1, 'resolved_review_ids': [2],
         'text': '报名费为50元。', 'citations': ['E2']}],
        'unknowns': [], 'unresolved_review_ids': []}
    state, _ = _run_semantic_tail(
        {'paragraphs': [
            {'text': '正式报名时间为10月1日至5日。', 'citations': ['E1']},
            {'text': '报名费为30元。', 'citations': ['E2']}],
         'unknowns': ['尚未核实：住宿安排']},
        asked_items=['报名时间', '报名费用'], evidence=evidence,
        review=review, correction=correction)
    assert [paragraph['text'] for paragraph in state['result']['paragraphs']] == [
        '正式报名时间为10月1日至5日。', '报名费为50元。']
    assert state['result']['unknowns'] == ['尚未核实：住宿安排']


def test_candidate_ledger_reports_parent_links_and_effective_caps(monkeypatch):
    script = Path(__file__).resolve().parents[3] / 'scripts' / 'ops' / 'candidate_ledger.py'
    spec = importlib.util.spec_from_file_location('candidate_ledger_test', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    captured = {}

    class Result:
        @staticmethod
        def fetchall():
            return [{'parent_request_id': 'a' * 32, 'step_key': 'retrieval:1:task',
                     'ledger_id': 'b' * 32, 'provider': 'firecrawl_search', 'status': 'settled'}]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        @staticmethod
        def execute(query, params):
            captured.update(query=query, params=params)
            return Result()

    monkeypatch.setattr(module, 'connect', lambda target: Connection())
    rows = module.ledger(Path('synthetic.pg.json'), 'a' * 32)
    assert rows[0]['parent_request_id'] == 'a' * 32
    assert rows[0]['ledger_id'] == 'b' * 32
    assert captured['params'] == ('a' * 32,) and 'p2_attempts' in captured['query']

    monkeypatch.setattr(module, 'RagBudget',
                        lambda target, run_id=None: SimpleNamespace(snapshot=lambda: {'model_requests': 0}))
    monkeypatch.setattr('security.web_scope.request_limits',
                        lambda: {'searches_per_request': 2, 'reads_per_request': 3})
    effective = module.limits(Path('synthetic.pg.json'))
    assert effective['graph_version'] == cloud_intent.GRAPH_VERSION
    assert effective['per_parent_request']['intent_model_calls'] == 1
    assert effective['per_parent_request']['answer_model_calls'] == 1
    assert effective['per_parent_request']['semantic_review_model_calls'] == 1
    assert effective['per_parent_request']['correction_model_calls'] == 1
    assert effective['per_parent_request']['retrieval_batches'] == 2
    assert effective['per_parent_request']['embedding_requests'] == 0

def _run_answer_contract(answer, *, evidence, asked_items, repair=None,
                         query_type='fact', repair_tail=True):
    """Exercise the answer/validate/repair tail without any supplier call."""
    budget = SimpleNamespace(snapshot=lambda: {'model_requests': 0})
    flow = rag_graph.Workflow(Path('synthetic.db'), budget, SimpleNamespace(model='simulated'))
    flow.review_tail = repair_tail
    state = rag_graph.new_state('请核对合成通知', [], 'c' * 32, 'd' * 32,
                                4_000_000_000, graph_version=cloud_intent.GRAPH_VERSION)
    state.update(merged_evidence=evidence, evidence_conflicts=[],
                 coverage={'asked': asked_items, 'covered': asked_items,
                           'partial': [], 'related': [], 'missing': []},
                 retrieval_batch_no=1, branch_results=[],
                 intent={'query_type': query_type})
    responses = {'answer': answer}
    if repair is not None:
        responses['answer_correct'] = repair
    calls = []
    captured = {}

    def supplier(current, key, messages, *_args, **_kwargs):
        calls.append(key)
        current['model_calls'] += 1
        captured.setdefault(key, []).append(messages)
        return AIMessage(content=json.dumps(responses[key], ensure_ascii=False))

    flow.model = supplier
    flow.candidate_answer(state)
    flow.candidate_validate(state)
    if state.get('candidate_review_route') == 'answer_correct':
        flow.answer_correct(state)
        flow.candidate_validate(state)
    return state, calls, captured


def test_answer_request_carries_full_schema_as_of_and_coverage():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, calls, captured = _run_answer_contract(
        {'paragraphs': [{'text': '报名时间为10月1日。', 'citations': ['E1']}], 'unknowns': []},
        evidence=evidence, asked_items=['报名时间'], query_type='discovery')
    assert calls == ['answer']
    system, user = captured['answer'][0]
    assert system['role'] == 'system'
    assert '过期' in system['content'] and '训练营、培训' in system['content']
    schema = json.loads(system['content'].split('符合以下Schema：', 1)[1])
    assert schema == cloud_intent.AnswerOutput.model_json_schema()
    citations = schema['$defs']['AnswerParagraph']['properties']['citations']
    assert citations['minItems'] == 1
    payload = json.loads(user['content'])
    assert payload['query_type'] == 'discovery'
    assert payload['as_of'] == datetime.now().date().isoformat()
    assert payload['coverage']['asked'] == ['报名时间']
    assert state['result']['status'] == 'ok'


def test_empty_citation_answer_gets_one_bounded_repair():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, calls, captured = _run_answer_contract(
        {'paragraphs': [{'text': '报名安排已经公布，但未核实具体时间。', 'citations': []}],
         'unknowns': []},
        evidence=evidence, asked_items=['报名时间'],
        repair={'paragraphs': [{'index': 0, 'text': '报名时间为10月1日。', 'citations': ['E1']}],
                'unknowns': []})
    assert calls == ['answer', 'answer_correct']
    repair_payload = json.loads(captured['answer_correct'][0][1]['content'])
    assert repair_payload['defects'] == ['answer_missing_citation']
    assert state['correction_calls'] == 1 and state['answer_repaired'] is True
    assert state['result']['status'] == 'ok'
    assert state['result']['paragraphs'][0]['text'] == '报名时间为10月1日。'
    assert state['result']['paragraphs'][0]['source_ids'] == [1]


def test_unrepairable_paragraph_goes_to_unknowns_and_valid_paragraph_survives():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, calls, _ = _run_answer_contract(
        {'paragraphs': [
            {'text': '报名时间为10月1日。', 'citations': ['E1']},
            {'text': '报名费为0元。', 'citations': []}], 'unknowns': []},
        evidence=evidence, asked_items=['报名时间'],
        repair={'paragraphs': [
            {'text': '报名时间为10月1日。', 'citations': ['E1']},
            {'text': '报名费为0元。', 'citations': []}], 'unknowns': []})
    # The repair budget is spent once; the second pass salvages instead of looping.
    assert calls == ['answer', 'answer_correct']
    assert [paragraph['text'] for paragraph in state['result']['paragraphs']] == [
        '报名时间为10月1日。']
    assert any(item.startswith('待核实：报名费为0元') for item in state['result']['unknowns'])
    assert state['result']['status'] == 'ok'
    assert state['result']['agent']['candidate']['answer_defects'] == ['answer_missing_citation']


def test_unknown_citation_is_diagnosed_and_valid_paragraphs_are_kept():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, calls, captured = _run_answer_contract(
        {'paragraphs': [
            {'text': '报名时间为10月1日。', 'citations': ['E1']},
            {'text': '报名费为50元。', 'citations': ['E9']}], 'unknowns': []},
        evidence=evidence, asked_items=['报名时间'],
        repair={'paragraphs': [{'text': '报名时间为10月1日。', 'citations': ['E1']}],
                'unknowns': ['报名费用未见明确说明']})
    repair_payload = json.loads(captured['answer_correct'][0][1]['content'])
    assert repair_payload['defects'] == ['answer_unknown_citation']
    assert calls == ['answer', 'answer_correct']
    assert [paragraph['text'] for paragraph in state['result']['paragraphs']] == [
        '报名时间为10月1日。']
    assert '报名费用未见明确说明' in state['result']['unknowns']


def test_repair_cannot_drop_valid_paragraphs_or_original_unknowns():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, calls, captured = _run_answer_contract(
        {'paragraphs': [
            {'text': '报名时间为10月1日。', 'citations': ['E1']},
            {'text': '报名费为0元。', 'citations': []}],
         'unknowns': ['原待核实：缴费方式以学院通知为准']},
        evidence=evidence, asked_items=['报名时间'],
        repair={'paragraphs': [{'index': 1, 'text': '报名费以学院通知为准。', 'citations': ['E1']}],
                'unknowns': ['新增待核实：体检安排']})
    # The repair answered only the defective paragraph and repeated neither the
    # valid paragraph nor the original unknowns; the program keeps both.
    assert calls == ['answer', 'answer_correct']
    assert [paragraph['text'] for paragraph in state['result']['paragraphs']] == [
        '报名时间为10月1日。', '报名费以学院通知为准。']
    assert '原待核实：缴费方式以学院通知为准' in state['result']['unknowns']
    assert '新增待核实：体检安排' in state['result']['unknowns']
    assert state['correction_calls'] == 1
    repair_payload = json.loads(captured['answer_correct'][0][1]['content'])
    assert repair_payload['valid_paragraphs'] == [
        {'index': 0, 'text': '报名时间为10月1日。', 'citations': ['E1']}]
    assert repair_payload['defect_paragraphs'] == [{'index': 1, 'text': '报名费为0元。'}]


def test_empty_repair_response_keeps_valid_answer_and_original_unknowns():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, calls, _ = _run_answer_contract(
        {'paragraphs': [
            {'text': '报名时间为10月1日。', 'citations': ['E1']},
            {'text': '报名费为0元。', 'citations': []}],
         'unknowns': ['原待核实：缴费方式以学院通知为准']},
        evidence=evidence, asked_items=['报名时间'],
        repair={'paragraphs': [], 'unknowns': []})
    assert calls == ['answer', 'answer_correct']
    assert [paragraph['text'] for paragraph in state['result']['paragraphs']] == [
        '报名时间为10月1日。']
    assert '原待核实：缴费方式以学院通知为准' in state['result']['unknowns']
    assert any(item.startswith('待核实：报名费为0元') for item in state['result']['unknowns'])
    assert state['result']['status'] == 'ok'
    assert state['result']['agent']['candidate']['answer_defects'] == ['answer_missing_citation']


def test_repair_unknowns_are_merged_without_duplicates():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, _, _ = _run_answer_contract(
        {'paragraphs': [{'text': '报名费为0元。', 'citations': []}],
         'unknowns': ['待核实：缴费方式']},
        evidence=evidence, asked_items=['报名时间'],
        repair={'paragraphs': [], 'unknowns': ['待核实：缴费方式', '新增：体检安排']})
    assert [paragraph['text'] for paragraph in state['result']['paragraphs']] == []
    assert state['result']['status'] == 'insufficient'
    assert state['result']['unknowns'].count('待核实：缴费方式') == 1
    assert '新增：体检安排' in state['result']['unknowns']


def test_repair_cannot_rewrite_a_validated_paragraph():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, calls, _ = _run_answer_contract(
        {'paragraphs': [
            {'text': '报名时间为10月1日。', 'citations': ['E1']},
            {'text': '报名费为0元。', 'citations': []}], 'unknowns': []},
        evidence=evidence, asked_items=['报名时间'],
        repair={'paragraphs': [
            {'index': 0, 'text': '报名时间改为11月1日。', 'citations': ['E1']},
            {'index': 1, 'text': '报名费以学院通知为准。', 'citations': ['E1']}],
            'unknowns': []})
    assert calls == ['answer', 'answer_correct']
    texts = [paragraph['text'] for paragraph in state['result']['paragraphs']]
    # Index 0 was already validated: the repair may not rewrite it.
    assert texts == ['报名时间为10月1日。', '报名费以学院通知为准。']
    assert '报名时间改为11月1日。' not in texts


def test_repair_without_a_defect_index_cannot_replace_anything():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, calls, _ = _run_answer_contract(
        {'paragraphs': [
            {'text': '报名时间为10月1日。', 'citations': ['E1']},
            {'text': '报名费为0元。', 'citations': []}], 'unknowns': []},
        evidence=evidence, asked_items=['报名时间'],
        repair={'paragraphs': [
            {'text': '报名费为0元。', 'citations': ['E1']},
            {'index': 5, 'text': '报名费为10元。', 'citations': ['E1']}],
            'unknowns': []})
    assert calls == ['answer', 'answer_correct']
    texts = [paragraph['text'] for paragraph in state['result']['paragraphs']]
    # Missing index and an index outside the defect list both stay unused.
    assert texts == ['报名时间为10月1日。']
    assert '报名费为10元。' not in texts
    assert any(item.startswith('待核实：报名费为0元') for item in state['result']['unknowns'])


def test_duplicate_repair_index_is_ignored():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, calls, _ = _run_answer_contract(
        {'paragraphs': [
            {'text': '报名时间为10月1日。', 'citations': ['E1']},
            {'text': '报名费为0元。', 'citations': []}], 'unknowns': []},
        evidence=evidence, asked_items=['报名时间'],
        repair={'paragraphs': [
            {'index': 1, 'text': '报名费为0元。', 'citations': ['E1']},
            {'index': 1, 'text': '报名费为10元。', 'citations': ['E1']}],
            'unknowns': []})
    assert calls == ['answer', 'answer_correct']
    texts = [paragraph['text'] for paragraph in state['result']['paragraphs']]
    # A duplicated index is ambiguous: neither candidate replaces the defect.
    assert texts == ['报名时间为10月1日。']
    assert '报名费为10元。' not in texts
    assert any(item.startswith('待核实：报名费为0元') for item in state['result']['unknowns'])


def test_answer_defects_are_diagnosed_without_a_repair_tail():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    flow = rag_graph.Workflow(Path('synthetic.db'),
                              SimpleNamespace(snapshot=lambda: {'model_requests': 0}),
                              SimpleNamespace(model='simulated'))
    state = rag_graph.new_state('请核对合成通知', [], 'c' * 32, 'd' * 32,
                                4_000_000_000, graph_version=cloud_intent.GRAPH_VERSION)
    state.update(merged_evidence=evidence, evidence_conflicts=[],
                 coverage={'asked': ['报名时间'], 'covered': ['报名时间'],
                           'partial': [], 'related': [], 'missing': []},
                 retrieval_batch_no=1, branch_results=[], intent={})
    responses = iter([
        {'paragraphs': [{'text': '报名安排已经公布。', 'citations': []}], 'unknowns': []},
        'not json',
    ])
    flow.model = lambda current, key, messages, *_args, **_kwargs: AIMessage(
        content=json.dumps(next(responses), ensure_ascii=False))
    flow.candidate_answer(state)
    flow.candidate_validate(state)
    # No repair tail: the defect is diagnosed and answered as a gap, never routed
    # into a correction the graph does not own.
    assert state.get('candidate_review_route') == 'success'
    assert state['result']['status'] == 'insufficient'
    assert state['result']['agent']['candidate']['answer_defects'] == ['answer_missing_citation']
    assert any('缺少可核实引用' in item for item in state['result']['unknowns'])

    state['candidate_raw_answer'] = None
    state['answer'] = 'not json'
    state['format_calls'] = 0
    flow.candidate_validate(state)
    assert state['result']['agent']['candidate']['answer_defects'] == ['answer_format_invalid']
    assert any('结构未通过校验' in item for item in state['result']['unknowns'])


def test_stale_evidence_location_fails_with_diagnosable_code():
    broken = _web_evidence('E1', '报名时间为10月1日。', ['报名时间'])
    broken['locator'] = ''
    with pytest.raises(ModelError) as unverified:
        _run_answer_contract(
            {'paragraphs': [{'text': '报名时间为10月1日。', 'citations': ['E1']}],
             'unknowns': []},
            evidence=[broken], asked_items=['报名时间'])
    assert unverified.value.code == 'answer_evidence_unverified'


def test_verbatim_paragraph_without_citation_is_bound_by_program_only():
    evidence = [_web_evidence('E1', '报名时间为10月1日。', ['报名时间'])]
    state, calls, _ = _run_answer_contract(
        {'paragraphs': [{'text': '报名时间为10月1日。', 'citations': []}], 'unknowns': []},
        evidence=evidence, asked_items=['报名时间'],
        repair={'paragraphs': [{'text': '报名时间为10月1日。', 'citations': ['E1']}],
                'unknowns': []})
    # A verbatim single-record match is provable; no repair call is spent.
    assert calls == ['answer']
    assert state['result']['status'] == 'ok'
    assert state['result']['paragraphs'][0]['source_ids'] == [1]
    assert state['candidate_raw_answer']['paragraphs'][0]['citations'] == ['E1']


def test_original_followup_snapshot_shape_ends_with_gap_not_error_code():
    """The recorded failure: 3 evidence rows, 1 paragraph, 0 citations."""
    evidence = [_web_evidence(f'E{index}', f'训练营安排第{index}段说明。', ['参加对象'])
                for index in (1, 2, 3)]
    answer = {'paragraphs': [{'text': '训练营面向全校在岗辅导员。', 'citations': []}],
              'unknowns': []}
    state, calls, _ = _run_answer_contract(
        answer, evidence=evidence, asked_items=['参加对象', '举办时间', '参加方式'],
        repair=answer)
    assert calls == ['answer', 'answer_correct']
    assert state['result']['status'] == 'insufficient'
    assert state['result']['paragraphs'] == []
    assert any(item.startswith('待核实：训练营面向全校在岗辅导员。')
               for item in state['result']['unknowns'])
    assert state['result']['agent']['candidate']['answer_defects'] == ['answer_missing_citation']


def test_related_only_discovery_still_reaches_the_answer_step(monkeypatch):
    """A title-less discovery question keeps related text instead of no_result."""
    asked = '近期辅导员可参加的比赛'
    local = cloud_intent.EvidenceRecord(
        source_kind='local_document', source_identity='document:8',
        version_or_url='content:camp;status:0', locator='正文字符1—60',
        excerpt='学校决定举办第七届辅导员素质能力提升训练营，面向全校在岗辅导员。',
        covered_items=[], related_items=[asked],
        coverage=[cloud_intent.ItemCoverage(item=asked, status='related')],
        fingerprint='9' * 64)
    data, calls = _run_parent_candidate(monkeypatch, {
        'local': cloud_intent.BranchResult(task_id='0' * 24, status='hit', evidence=[local],
                                          detail_code='local_related_candidates'),
        'web': cloud_intent.BranchResult(task_id='0' * 24, status='no_result', evidence=[],
                                         detail_code='web_no_result'),
    }, asked_items=[asked])
    assert calls['answer'] == 1, (data.get('fail'), data.get('trace'), data.get('coverage'))
    assert data.get('fail') is None
    assert len(data['merged_evidence']) == 1
    assert data['coverage']['related'] == [asked]
    assert data['coverage']['covered'] == []
    assert data['result']['status'] == 'ok'
    assert any(row.get('detail_code') == 'local_related_candidates'
               for row in data['branch_results']), data['branch_results']
