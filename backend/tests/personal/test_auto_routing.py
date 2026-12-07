"""Fourth step: program-owned routing, knowledge answers and legacy compatibility."""
from pathlib import Path
from types import SimpleNamespace
import json

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from agent import cloud_intent, rag_graph
from api.application import AgentAskInput
from api.conversation_api import Prepare
from integrations.llm_client import ModelError


def output(**updates):
    value = {'is_followup': False, 'needs_clarification': False,
             'clarification_question': '', 'query_object': '青桐机器人竞赛',
             'asked_items': ['报名时间'], 'rewritten_query': '青桐机器人竞赛什么时候报名？',
             'answer_mode': 'evidence', 'suggested_branches': ['local'],
             'relation': 'new', 'focus_keys': []}
    value.update(updates)
    return value


def _intent(**updates):
    return cloud_intent.IntentOutput.model_validate(output(**updates))


def _evidence():
    return cloud_intent.EvidenceRecord(
        source_kind='local_document', source_identity='document:1',
        version_or_url='content:local;status:0', locator='正文字符1—20',
        excerpt='网上报名时间为10月1日。', covered_items=['报名时间'],
        fingerprint='a' * 64)


def _run_v4(monkeypatch, branch_results, *, asked_items, query, routing='auto',
            available=False, suggested=('local', 'web')):
    calls = {'branches': [], 'answer': 0, 'web_contexts': []}
    flow = rag_graph.Workflow(Path('synthetic.db'),
                              SimpleNamespace(snapshot=lambda: {'model_requests': 0}),
                              SimpleNamespace(model='synthetic'))
    flow.scope = lambda state: None
    monkeypatch.setattr(rag_graph.Workflow, 'web_available',
                        staticmethod(lambda target: available))

    def intent(state):
        value = _intent(asked_items=asked_items, suggested_branches=list(suggested),
                        query_object=query, rewritten_query=query)
        state['intent'] = cloud_intent.metadata(
            value, cloud_intent.task_seeds(state['request_id'], value))
        if value.needs_clarification:
            state['conversation_clarification'] = value.clarification_question

    flow.intent = intent

    def local_supplier(task, target):
        calls['branches'].append(task.branch)
        value = branch_results['local']
        return (value(task) if callable(value) else value).model_copy(
            update={'task_id': task.task_id})

    def web_supplier(task, target, budget, screening_context=None):
        calls['branches'].append(task.branch)
        calls['web_contexts'].append(screening_context)
        value = branch_results['web']
        return (value(task) if callable(value) else value).model_copy(
            update={'task_id': task.task_id})

    monkeypatch.setattr(cloud_intent, 'validate_evidence_version', lambda *args: None)
    monkeypatch.setattr('agent.local_retrieval_graph.run_local_retrieval', local_supplier)
    monkeypatch.setattr('agent.web_retrieval_graph.retrieve_web_task', web_supplier)

    def answer(state):
        calls['answer'] += 1
        state['result'] = {'status': 'ok' if state['merged_evidence'] else 'insufficient',
                           'sources': state['merged_evidence'], 'agent': {}}

    flow.candidate_answer = answer
    flow.candidate_validate = lambda state: None
    graph = flow.build_candidate(InMemorySaver())
    state = rag_graph.new_state(query, [], '1' * 32, '2' * 32, 4_000_000_000,
                                web=True, graph_version=cloud_intent.GRAPH_VERSION,
                                routing=routing)
    return graph.invoke({'data': state},
                        {'configurable': {'thread_id': router_thread()}})['data'], calls


def router_thread():
    import uuid
    return uuid.uuid4().hex


def test_auto_routing_uses_program_rules():
    local = _intent(suggested_branches=['local'])
    web = _intent(suggested_branches=['local', 'web'])
    ordinary = _intent(suggested_branches=['local', 'web'],
                       query_object='青桐机器人竞赛', asked_items=['竞赛规则'],
                       rewritten_query='青桐机器人竞赛的校内规则是什么？')
    timely = _intent(suggested_branches=['local', 'web'],
                     asked_items=['报名时间'],
                     rewritten_query='北京工业大学2026年报名时间是什么？')
    assert cloud_intent.routing_for(None) == 'auto'
    assert cloud_intent.routing_for(True) == 'web'
    assert cloud_intent.routing_for(False) == 'local'
    assert cloud_intent.program_branches(
        web, web_enabled=True, routing='auto', web_available=False) == ['local']
    assert cloud_intent.routing_reason(
        web, routing='auto', branches=['local'], web_available=False,
        explicit_web=False) == 'web_unavailable'
    assert cloud_intent.program_branches(
        ordinary, web_enabled=True, routing='auto', web_available=True) == ['local']
    assert cloud_intent.routing_reason(
        ordinary, routing='auto', branches=['local'], web_available=True,
        explicit_web=False) == 'local_first'
    assert cloud_intent.program_branches(
        timely, web_enabled=True, routing='auto', web_available=True) == ['local', 'web']
    assert cloud_intent.routing_reason(
        timely, routing='auto', branches=['local', 'web'], web_available=True,
        explicit_web=False) == 'time_sensitive'
    assert cloud_intent.program_branches(
        web, web_enabled=True, routing='auto', web_available=True,
        explicit_web=True) == ['local', 'web']
    assert cloud_intent.program_branches(
        local, web_enabled=True, routing='web') == ['local', 'web']
    assert cloud_intent.program_branches(
        local, web_enabled=True, routing='local') == ['local']
    assert cloud_intent.program_branches(
        cloud_intent.IntentOutput.model_validate(output(
            needs_clarification=True, clarification_question='请补充竞赛名称')),
        web_enabled=True, routing='auto') == []


def test_time_sensitive_question_gets_parallel_web_without_url(monkeypatch):
    web = cloud_intent.BranchResult(
        task_id='0' * 24, status='hit', evidence=[cloud_intent.EvidenceRecord(
            source_kind='public_web', source_identity='北工大官网',
            version_or_url='https://www.bjut.edu.cn/zs.htm', locator='正文第1段',
            excerpt='2026年报名时间为10月1日。', covered_items=['报名时间'],
            fingerprint='b' * 64)])
    data, calls = _run_v4(
        monkeypatch, {'local': cloud_intent.BranchResult(
            task_id='0' * 24, status='no_result', evidence=[]), 'web': web},
        asked_items=['报名时间'], query='北京工业大学2026年报名时间是什么？',
        available=True)
    assert calls['branches'] == ['local', 'web'], (data.get('trace'), calls)
    assert calls['answer'] == 1
    assert data['result']['status'] == 'ok'


def test_ordinary_local_question_stays_local(monkeypatch):
    local = cloud_intent.BranchResult(
        task_id='0' * 24, status='hit', evidence=[cloud_intent.EvidenceRecord(
            source_kind='local_document', source_identity='document:1',
            version_or_url='content:local;status:0', locator='正文字符1—20',
            excerpt='参赛规则见附件。', covered_items=['竞赛规则'],
            fingerprint='a' * 64)])
    data, calls = _run_v4(
        monkeypatch, {'local': local, 'web': lambda task: pytest.fail(
            'web must not be dispatched')},
        asked_items=['竞赛规则'], query='青桐机器人竞赛的校内规则是什么？', available=True)
    assert calls['branches'] == ['local'], (data.get('trace'), calls)
    assert calls['answer'] == 1


def test_missing_local_item_triggers_one_web_supplement(monkeypatch):
    local_first = cloud_intent.BranchResult(
        task_id='0' * 24, status='no_result', evidence=[],
        detail_code='local_no_result')
    local_second = cloud_intent.BranchResult(
        task_id='0' * 24, status='hit', evidence=[cloud_intent.EvidenceRecord(
            source_kind='local_document', source_identity='document:1',
            version_or_url='content:local;status:0', locator='正文字符1—20',
            excerpt='参赛规则见附件。', covered_items=['竞赛规则'],
            fingerprint='a' * 64)])
    web = cloud_intent.BranchResult(
        task_id='0' * 24, status='hit', evidence=[cloud_intent.EvidenceRecord(
            source_kind='public_web', source_identity='北工大官网',
            version_or_url='https://www.bjut.edu.cn/exam.htm', locator='正文第1段',
            excerpt='参赛规则以官网通知为准。', covered_items=['竞赛规则'],
            fingerprint='c' * 64)])

    def local_supplier(task):
        return local_first if task.round_no == 1 else local_second

    data, calls = _run_v4(
        monkeypatch, {'local': local_supplier, 'web': web},
        asked_items=['竞赛规则'],
        query='青桐机器人竞赛的规则是什么？', available=True)
    assert calls['branches'][0] == 'local'
    assert 'web' in calls['branches'], (data.get('trace'), calls)
    assert calls['branches'].count('web') == 1
    assert calls['answer'] == 1, (data.get('fail'), data.get('trace'), calls,
                                  data.get('coverage'))
    assert data['routing_program']['reason'] == 'auto_local_missing'
    assert data['coverage']['missing'] == []


def test_knowledge_question_answers_without_retrieval(monkeypatch):
    flow = rag_graph.Workflow(Path('synthetic.db'),
                              SimpleNamespace(snapshot=lambda: {}),
                              SimpleNamespace(model='synthetic'))
    flow.scope = lambda state: None

    def intent(state):
        value = _intent(answer_mode='knowledge', asked_items=['概念解释'],
                        suggested_branches=[])
        state['intent'] = cloud_intent.metadata(
            value, cloud_intent.task_seeds(state['request_id'], value))

    flow.intent = intent
    flow.model = lambda *args, **kwargs: AIMessage(content=json.dumps({
        'paragraphs': [{'text': '递归是函数调用自身的编程方法。'}], 'unknowns': []}))
    monkeypatch.setattr('agent.local_retrieval_graph.run_local_retrieval',
                        lambda *args: pytest.fail('knowledge must not retrieve'))
    monkeypatch.setattr('agent.web_retrieval_graph.retrieve_web_task',
                        lambda *args, **kwargs: pytest.fail('knowledge must not retrieve'))
    graph = flow.build_candidate(InMemorySaver())
    state = rag_graph.new_state('什么是递归？', [], '1' * 32, '2' * 32,
                                4_000_000_000, web=True,
                                graph_version=cloud_intent.GRAPH_VERSION, routing='auto')
    data = graph.invoke({'data': state}, {'configurable': {'thread_id': 'knowledge'}})['data']
    assert data['result']['status'] == 'ok', data.get('fail')
    assert data['result']['paragraphs'][0]['text'].startswith('递归')
    assert data['result']['sources'] == []
    assert data['result']['agent']['candidate']['routing']['mode'] == 'knowledge'


def test_clarification_keeps_step_one_plan_route():
    data = {'intent': {'answer_mode': 'evidence'}, 'conversation_clarification': '请补充竞赛名称'}
    assert rag_graph.Workflow.after_candidate_intent({'data': data}) == 'plan'
    assert cloud_intent.task_seeds('1' * 32, _intent(
        needs_clarification=True, clarification_question='请补充竞赛名称')) == []


def test_web_restriction_keeps_local_evidence_and_marks_unverified(monkeypatch):
    flow = rag_graph.Workflow(Path('synthetic.db'),
                              SimpleNamespace(snapshot=lambda: {}),
                              SimpleNamespace(model='synthetic'))
    record = _evidence()
    flow.target = Path('synthetic.db')
    monkeypatch.setattr('persistence.storage.get_document',
                        lambda target, document_id: {'title': '合成招生简章',
                                                     'url': 'https://www.bjut.edu.cn/a.htm'})
    state = rag_graph.new_state('报名时间是什么？', [], '1' * 32, '2' * 32,
                                4_000_000_000, web=True,
                                graph_version=cloud_intent.GRAPH_VERSION, routing='auto')
    state['intent'] = {'asked_items': ['报名时间']}
    state['merged_evidence'] = [dict(record.model_dump(), key='E1')]
    state['coverage'] = {'asked': ['报名时间'], 'covered': ['报名时间'], 'missing': []}
    state['dispatched_tasks'] = {'f' * 24: {'task_id': 'f' * 24, 'round_no': 1,
                                            'branch': 'web', 'query': '报名时间',
                                            'items': ['报名时间']}}
    state['branch_results'] = [{'task_id': 'f' * 24, 'status': 'restricted',
                                'detail_code': 'web_budget_exhausted', 'evidence': []}]
    state['candidate_raw_answer'] = {
        'paragraphs': [{'text': '网上报名时间为10月1日。', 'citations': ['E1']}],
        'unknowns': []}
    state['retrieval_batch_no'] = 1
    flow.candidate_validate(state)
    result = state['result']
    assert result['status'] == 'ok'
    assert [source['origin'] for source in result['sources']] == ['local']
    assert result['agent']['web']['attempted'] is True
    assert result['agent']['web']['enabled'] is False
    assert '官网未核实' in result['agent']['web']['notice']
    assert '仅依据本地资料' in result['agent']['web']['notice']
    assert result['agent']['candidate']['routing']['web_status'] == 'restricted'


def test_api_omitted_web_means_auto_and_explicit_values_are_kept():
    base = {'query': '什么是递归？', 'thread_id': '1' * 32,
            'client_token': '2' * 32}
    assert Prepare(**base).web is None
    assert Prepare(**base, web=True).web is True
    assert Prepare(**base, web=False).web is False
    with pytest.raises(Exception):
        Prepare(**base, web='false')
    assert AgentAskInput(query='什么是递归？').web is None


def test_step3_graph_stays_frozen_without_knowledge_node():
    flow = rag_graph.Workflow(Path('synthetic.db'), SimpleNamespace(), SimpleNamespace())
    step3 = flow.build_step3_candidate(InMemorySaver())
    current = flow.build_candidate(InMemorySaver())
    assert 'knowledge_answer' not in step3.nodes
    assert 'knowledge_answer' in current.nodes
    assert 'semantic_review' in step3.nodes


def test_official_url_survives_intent_rewrite_in_web_task(monkeypatch):
    flow = rag_graph.Workflow(Path('synthetic.db'), SimpleNamespace(), SimpleNamespace())
    monkeypatch.setattr(rag_graph.Workflow, 'web_available',
                        staticmethod(lambda target: True))
    url = 'https://www.bjut.edu.cn/notice/2026.htm'
    state = rag_graph.new_state('请读取 ' + url + ' 的报名安排', [], '1' * 32, '2' * 32,
                                4_000_000_000, web=True,
                                graph_version=cloud_intent.GRAPH_VERSION, routing='auto')
    value = _intent(asked_items=['报名时间'], suggested_branches=['local', 'web'],
                    query_object='报名安排', rewritten_query='报名安排')
    state['intent'] = cloud_intent.metadata(value, cloud_intent.task_seeds(state['request_id'], value))
    flow.prepare_dispatch(state)
    web_tasks = [task for task in state['retrieval_tasks'] if task['branch'] == 'web']
    assert len(web_tasks) == 1
    assert url in web_tasks[0]['query']


def test_auto_without_web_capability_marks_time_sensitive_unverified(monkeypatch):
    flow = rag_graph.Workflow(Path('synthetic.db'), SimpleNamespace(), SimpleNamespace())
    monkeypatch.setattr(rag_graph.Workflow, 'web_available',
                        staticmethod(lambda target: False))
    state = rag_graph.new_state('北京工业大学2026年报名时间是什么？', [], '1' * 32, '2' * 32,
                                4_000_000_000, web=True,
                                graph_version=cloud_intent.GRAPH_VERSION, routing='auto')
    value = _intent(asked_items=['报名时间'], suggested_branches=['local', 'web'],
                    query_object=state['query'], rewritten_query=state['query'])
    state['intent'] = cloud_intent.metadata(value, cloud_intent.task_seeds(state['request_id'], value))
    flow.prepare_dispatch(state)
    assert state['routing_program']['reason'] == 'web_unavailable'
    assert '官网未核实' in state['routing_program']['web_notice']
    assert [task['branch'] for task in state['retrieval_tasks']] == ['local']


def test_v4_candidate_sources_replay_without_freshness(monkeypatch):
    seen = []
    monkeypatch.setattr(cloud_intent, 'validate_evidence_version',
                        lambda candidate, target: seen.append(candidate))
    monkeypatch.setattr('agent.rag_agent._official_url', lambda url: True)
    candidate = {'source_kind': 'public_web', 'source_identity': '官网',
                 'version_or_url': 'https://www.bjut.edu.cn/a.htm',
                 'locator': '正文', 'excerpt': '报名时间。', 'covered_items': ['报名时间'],
                 'fingerprint': 'd' * 64}
    local = {'_candidate_evidence': dict(candidate, source_kind='local_document'),
             'source_kind': 'local_document'}
    rag_graph.validate_sources([
        {'origin': 'external', 'url': candidate['version_or_url'],
         '_candidate_evidence': candidate},
        {'origin': 'local', **local}], Path('synthetic.db'), external_fresh=True)
    assert any(candidate['source_kind'] == 'local_document' for candidate in seen)
    with pytest.raises(ModelError):
        rag_graph.validate_sources([{'origin': 'external', 'url': candidate['version_or_url'],
                                     'collected_at': '1970-01-01T00:00:00+00:00'}],
                                   Path('synthetic.db'), external_fresh=True)


def test_v4_stored_routing_conflict_is_rejected_before_graph(monkeypatch):
    completed = {'status': 'ok', 'message': '', 'paragraphs': [], 'sources': [],
                 'unknowns': [], 'retrieval': {'hits': []}, 'agent': {}}

    class FakeStore:
        saved = None

        def __init__(self, target):
            self.target = target

        def get(self, request_id, thread_id):
            return {'query': '问题', 'status': 'done',
                    'result_json': json.dumps(completed),
                    'input_json': json.dumps({'graph_version': cloud_intent.GRAPH_VERSION,
                                              'web': True, 'routing': 'web'})}

        def lock(self, thread_id):
            from contextlib import contextmanager
            @contextmanager
            def held():
                yield
            return held()

        def completed(self, request_id, result):
            FakeStore.saved = result

    monkeypatch.setattr(rag_graph, 'is_postgres', lambda target: True)
    monkeypatch.setattr(rag_graph, 'Store', FakeStore)
    monkeypatch.setattr(rag_graph, 'assert_ready', lambda target: None)
    monkeypatch.setattr('integrations.local_model.route', lambda target: {'generation_mode': 'cloud'})
    monkeypatch.setattr('integrations.local_model.settings_for',
                        lambda target: SimpleNamespace(model='synthetic'))
    monkeypatch.setattr('integrations.local_model.require_model', lambda target: None)
    monkeypatch.setattr('agent.rag_agent.RagBudget',
                        lambda target: SimpleNamespace(snapshot=lambda: {}))
    monkeypatch.setattr(rag_graph.Workflow, 'build_candidate',
                        lambda *args, **kwargs: pytest.fail('conflict must not build the graph'))
    result = rag_graph._ask('问题', Path('synthetic.db'), [], request_id='1' * 32,
                            thread_id='2' * 32, explicit_retry=False, web=False,
                            graph_version=cloud_intent.GRAPH_VERSION)
    assert result['error_code'] == 'rag_step_conflict'
    assert FakeStore.saved['error_code'] == 'rag_step_conflict'
