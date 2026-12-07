"""Discussion interpretation and PostgreSQL recovery contracts; no inference."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from uuid import uuid4
import pytest

HOME = Path(__file__).resolve().parents[1]
from conversations import conversation_memory as memory
from persistence.conversation_store import Conversations, upgrade
from agent.rag_state import connect, Store
from integrations.llm_client import ModelError


def topic():
    return {**memory.empty_state(), 'topic_query':'2026年本科生有哪些竞赛',
            'constraints':{'audiences':['本科生'], 'explicit_years':['2026'], 'relative_time':[]},
            'items':[{'key':'d1','document_id':1,'title':'合成青桐机器人竞赛'},
                     {'key':'d2','document_id':2,'title':'合成青岚设计竞赛'}]}


def proposal(query='', relation='followup', keys=None):
    return {'relation':relation,'query':query,'focus_keys':keys or [],'clarification':''}


def test_ordinal_uses_rendered_order_over_model_guess():
    value = memory.enforce('第二个怎么报名？', topic(), proposal('错误对象', keys=['d1']))
    assert value['focus_keys'] == ['d2']
    assert '青岚' in value['query'] and '青桐' not in value['query'] and '报名' in value['query']


@pytest.mark.parametrize('query', ['第九个怎么报名？','它的截止时间呢？','这个要什么条件？'])
def test_ambiguous_reference_clarifies(query):
    assert memory.enforce(query, topic(), proposal('猜测第一项', keys=['d1']))['relation'] == 'clarify'


def test_focused_reference_and_conditions_override():
    state = topic(); state['focus_keys'] = ['d2']
    value = memory.enforce('那研究生呢？', state, proposal('本科生报名资格'))
    assert value['focus_keys'] == ['d2']
    assert '研究生' in value['query'] and '本科生' not in value['query']
    value = memory.enforce('那2027年呢？', state, proposal('2026年竞赛资格'))
    assert '2027' in value['query'] and '2026' not in value['query']


@pytest.mark.parametrize('query', ['截止时间呢？','它什么时候截止？','那研究生能参加吗？','几点关门？'])
def test_explicit_focus_overrides_unnecessary_model_clarification(query):
    state = topic(); state['focus_keys'] = ['d2']
    value = memory.enforce(query, state, proposal(relation='clarify'))
    assert value['relation'] == 'followup' and value['focus_keys'] == ['d2']


def test_overview_change_reopens_library_instead_of_pinning_one_document():
    state = topic(); state['focus_keys'] = ['d2']
    value = memory.enforce('那研究生有哪些竞赛？', state, proposal('本科生有哪些竞赛', keys=['d2']))
    assert value['focus_keys'] == [] and '研究生' in value['query'] and '本科生' not in value['query']


def test_new_topic_drops_old_conditions_and_references():
    value = memory.enforce('合成图书馆几点开门？', topic(), proposal('任意改写', relation='new'))
    assert value == proposal('合成图书馆几点开门？', relation='new')


def test_invalid_model_key_and_extra_fields_fail_closed():
    assert memory.enforce('怎么报名？', topic(), proposal(keys=['invented']))['relation'] == 'clarify'
    with pytest.raises(ValueError):
        memory.enforce('怎么报名？', topic(), {**proposal(), 'unsupported_fact':'x'})


def test_explicit_year_replaces_relative_current_scope():
    state = topic(); state['constraints']['relative_time'] = ['当前']
    value = memory.enforce('那2025年有哪些竞赛？', state, proposal('当前2026年本科生竞赛'))
    assert '当前' not in value['query'] and '2026' not in value['query'] and '2025' in value['query']
    assert memory.constraints('明年的竞赛')['explicit_years'] == [str(memory.query_analysis.today().year+1)]
    assert memory.constraints('《2026年合成研究生竞赛》怎么报名？')['explicit_years'] == []
    value = memory.enforce('当前有哪些竞赛？', state, proposal('2026年本科生有哪些竞赛'))
    assert '2026' not in value['query'] and '当前' in value['query']


def test_answering_clarification_retains_the_pending_question():
    state = topic(); state['pending_question'] = '它什么时候截止？'
    value = memory.enforce('第二个', state, proposal())
    assert value['focus_keys'] == ['d2'] and '截止' in value['query']


def test_subjectful_first_question_is_not_mistaken_for_a_missing_topic():
    assert not memory.FOLLOWUP.search('合成青岚竞赛的截止时间是什么？')
    assert not memory.FOLLOWUP.search('合成机器人竞赛怎么报名？')
    assert memory.FOLLOWUP.search('截止时间呢？')


def test_memory_input_has_fixed_budget_and_never_modifies_snapshot(monkeypatch):
    state = topic()
    state['items'] = [dict(state['items'][0], key='d'+str(i), document_id=i, title='合成资料'*30) for i in range(8)]
    payload = {'state':state,'recent_questions':['历史问题'*60]*3,'version':1,'state_revision':15}
    original = deepcopy(payload)
    monkeypatch.setattr(memory, 'visible_items', lambda value, target:deepcopy(value['items']))
    bounded = memory.bounded_context(payload, None, '这项怎么报名？')
    assert len(memory.encode(bounded).encode()) <= memory.CONTEXT_BYTES
    assert payload == original


def test_memory_source_order_follows_paragraphs_not_hit_scores():
    result = {'sources':[{'citation_id':1,'document_id':10,'title':'甲'},
                         {'citation_id':2,'document_id':20,'title':'乙'}],
              'paragraphs':[{'source_ids':[2]},{'source_ids':[2]},{'source_ids':[1]}]}
    assert [item['document_id'] for item in memory.source_items(result)] == [20,10]
    result['paragraphs'] = [{'source_ids':[1,2]}]
    assert memory.source_items(result) == []


def test_legacy_bootstrap_never_skips_a_newer_topic_to_revive_an_old_answer():
    rows = [{'query':'合成新话题没有资料','result_json':memory.encode({'status':'insufficient'}),'request_id':'new','turn_no':2},
            {'query':'合成旧话题','result_json':memory.encode({'status':'ok','sources':[{'citation_id':1,'document_id':1,'title':'旧事项'}],
                'paragraphs':[{'source_ids':[1],'text':'OLD_ANSWER_MUST_NOT_BECOME_CONTEXT'}]}),'request_id':'old','turn_no':1}]
    value = memory.bootstrap(rows)
    assert value['topic_query'] == '合成新话题没有资料' and value['items'] == []
    assert 'OLD_ANSWER' not in memory.encode(value)


def test_refused_turn_is_not_adopted_and_does_not_revive_an_older_topic():
    # b9f24a5684d541a59d45258e4e27cabd was refused in the scope stage with no answer.
    # It stays in the thread as an audit record but may not become the topic, and the
    # still older answered turn must not be revived either.
    rows = [{'query':'根据《合成训练营通知》说明比赛时间和地点','request_id':'denied','turn_no':2,
             'result_json':memory.encode({'status':'error','error_code':'cloud_material_denied',
                                          'message':'当前内容未经本批次外发授权，请求已在发送前拒绝。'})},
            {'query':'合成旧话题','request_id':'old','turn_no':1,
             'result_json':memory.encode({'status':'ok','sources':[{'citation_id':1,'document_id':1,'title':'旧事项'}],
                                          'paragraphs':[{'source_ids':[1],'text':'OLD_ANSWER_MUST_NOT_BECOME_CONTEXT'}]})}]
    value = memory.bootstrap(rows)
    assert value == memory.empty_state()
    assert 'OLD_ANSWER' not in memory.encode(value)
    assert memory.refused(rows[0]['result_json']) and not memory.refused(rows[1]['result_json'])


def test_answered_turn_is_still_adopted_as_the_topic():
    rows = [{'query':'合成有效话题','request_id':'ok','turn_no':1,
             'result_json':memory.encode({'status':'ok','sources':[{'citation_id':1,'document_id':8,'title':'合成训练营'}],
                                          'paragraphs':[{'source_ids':[1]}]})}]
    value = memory.bootstrap(rows)
    assert value['topic_query'] == '合成有效话题'
    assert [item['document_id'] for item in value['items']] == [8]


def test_revoked_item_retains_ordinal_position_and_cannot_be_selected(monkeypatch):
    from persistence import storage; from integrations import local_model
    monkeypatch.setattr(storage, 'get_document', lambda target, did: {'enabled':did==2, 'title':'合成有效资料'})
    monkeypatch.setattr(local_model, 'evidence_allowed', lambda *args:True)
    state = topic(); state['items'] = memory.visible_items(state, None)
    assert [i['key'] for i in state['items']] == ['d1','d2']
    assert not state['items'][0]['available']
    assert memory.enforce('第一个怎么报名？', state, proposal())['relation'] == 'clarify'
    assert memory.enforce('第二个怎么报名？', state, proposal())['focus_keys'] == ['d2']


@pytest.fixture(scope='module')
def target():
    value = os.environ.get('P33_CONVERSATION_TEST_TARGET')
    if not value: pytest.skip('Explicit fresh restored target required')
    from persistence.postgres_store import configuration
    assert configuration(Path(value))['database'].startswith('bjut_p1_conv_mt_')
    upgrade(value)
    return Path(value)


def prepare(target, query='合成青桐竞赛介绍', tid=None):
    return Conversations(target).prepare(query, tid, uuid4().hex)


def complete(target, ids, query, relation='new', status='insufficient'):
    value = proposal(query, relation=relation)
    with connect(target) as c:
        c.execute('UPDATE p33_turn_contexts SET resolution_json=%s WHERE request_id=%s',
                  (memory.encode(value), ids['request_id']))
    result = {'kind':'qa','query':query,'status':status,'message':'合成验证，无事实依据',
              'paragraphs':[],'sources':[],'unknowns':[], 'retrieval':{'query':query,'hits':[]}, 'agent':{}}
    Store(target).completed(ids['request_id'], result)
    return result


def saved(target, tid):
    with connect(target) as c:
        row = c.execute('SELECT * FROM p33_conversation_states WHERE thread_id=%s', (tid,)).fetchone()
    return {**row, 'state':json.loads(row['state_json'])}


def test_context_is_frozen_at_prepare_and_isolated_per_conversation(target):
    first = prepare(target)
    payload = memory.load(target, first['request_id'], first['thread_id'])
    assert payload['input']['state']['last_turn'] == 0
    result = complete(target, first, '合成青桐竞赛介绍')
    memory.finish(target, first['request_id'], first['thread_id'], result)
    second = prepare(target, '那怎么报名？', first['thread_id'])
    assert memory.load(target, second['request_id'], first['thread_id'])['input']['state']['topic_query'] == '合成青桐竞赛介绍'
    assert memory.load(target, first['request_id'], first['thread_id'])['input_json'] == payload['input_json']
    other = prepare(target, '它怎么报名？')
    assert memory.load(target, other['request_id'], other['thread_id'])['input']['state'] == memory.empty_state()
    with pytest.raises(ModelError, match='rag_request_unknown'):
        Conversations(target).run('合成', other['thread_id'], second['request_id'])


def test_completion_crash_gap_is_repaired_before_next_question(target):
    first = prepare(target)
    complete(target, first, '合成青桐竞赛介绍')  # Deliberately omit finish(), like process termination.
    second = prepare(target, '怎么报名？', first['thread_id'])
    assert memory.load(target, second['request_id'], first['thread_id'])['input']['state']['last_request_id'] == first['request_id']
    assert saved(target, first['thread_id'])['last_turn'] == 1


def test_old_replay_cannot_rewind_topic_and_completion_is_idempotent(target):
    first = prepare(target); first_result = complete(target, first, '合成竞赛')
    memory.finish(target, first['request_id'], first['thread_id'], first_result)
    second = prepare(target, '合成图书馆开放', first['thread_id'])
    second_result = complete(target, second, '合成图书馆开放')
    memory.finish(target, second['request_id'], first['thread_id'], second_result)
    before = saved(target, first['thread_id'])
    memory.finish(target, first['request_id'], first['thread_id'], first_result)
    memory.finish(target, second['request_id'], first['thread_id'], second_result)
    assert saved(target, first['thread_id']) == before
    assert before['state']['topic_query'] == '合成图书馆开放'


def test_missing_facts_do_not_revert_the_users_new_conditions(target):
    ids = prepare(target, '2026年本科生竞赛')
    result = complete(target, ids, '2026年本科生竞赛')
    memory.finish(target, ids['request_id'], ids['thread_id'], result)
    second = prepare(target, '那2027年研究生呢？', ids['thread_id'])
    result = complete(target, second, '2027年研究生竞赛', relation='followup')
    memory.finish(target, second['request_id'], ids['thread_id'], result)
    value = saved(target, ids['thread_id'])['state']
    assert value['constraints']['audiences'] == ['研究生']
    assert value['constraints']['explicit_years'] == ['2027']
    assert value['items'] == []


def test_error_and_uncertain_results_never_update_confirmed_memory(target):
    ids = prepare(target); result = complete(target, ids, '合成未完成问题', status='error')
    memory.finish(target, ids['request_id'], ids['thread_id'], result)
    with connect(target) as c:
        assert c.execute('SELECT count(*) AS n FROM p33_conversation_states WHERE thread_id=%s', (ids['thread_id'],)).fetchone()['n'] == 0


def test_legacy_request_without_context_keeps_legacy_semantics(target):
    ids = prepare(target)
    with connect(target) as c:
        c.execute('DELETE FROM p33_turn_contexts WHERE request_id=%s', (ids['request_id'],))
    assert memory.load(target, ids['request_id'], ids['thread_id']) is None


def test_stale_space_policy_cannot_restore_a_snapshot(target):
    ids = prepare(target)
    with connect(target) as c:
        c.execute('UPDATE p3_request_spaces SET policy_revision=policy_revision+1 WHERE request_id=%s', (ids['request_id'],))
    with pytest.raises(ModelError, match='space_state_stale'):
        memory.load(target, ids['request_id'], ids['thread_id'])


def test_saved_resolution_reused_without_another_model_call(target, monkeypatch):
    ids = prepare(target, '合成首次问题')
    with connect(target) as c:
        c.execute('UPDATE p33_turn_contexts SET resolution_json=%s WHERE request_id=%s',
                  (memory.encode(proposal('合成首次问题', relation='new')), ids['request_id']))
    class Workflow:
        def model(self, *args, **kwargs): pytest.fail('Saved interpretation must not infer again')
    workflow = Workflow(); workflow.target = target
    state = {'query':'合成首次问题', 'request_id':ids['request_id'], 'messages':[{'role':'system','content':'System'}]}
    memory.resolve(workflow, state, memory.load(target, ids['request_id'], ids['thread_id']))
    assert state['query'] == '合成首次问题' and state['discussion']['relation'] == 'new'


def test_no_history_pronoun_requests_clarification_without_inference(target):
    ids = prepare(target, '它怎么报名？')
    class Workflow:
        def model(self, *args, **kwargs): pytest.fail('No topic to resolve')
    workflow = Workflow(); workflow.target = target
    state = {'query':'它怎么报名？', 'request_id':ids['request_id'], 'messages':[{'role':'system','content':'System'}]}
    memory.resolve(workflow, state, memory.load(target, ids['request_id'], ids['thread_id']))
    assert state['conversation_clarification']


def test_context_manager_binding_cleared_after_execution_failure(target, monkeypatch):
    ids = prepare(target)
    def fail(*args, **kwargs):
        assert memory.current_turn.get()['request_id'] == ids['request_id']
        raise RuntimeError('Synthetic stop')
    monkeypatch.setattr('agent.rag_agent.ask', fail)
    with pytest.raises(RuntimeError, match='Synthetic stop'):
        Conversations(target).run('合成青桐竞赛介绍', ids['thread_id'], ids['request_id'])
    assert memory.current_turn.get() is None


def test_native_interpreter_schema_and_uncertain_retry_keep_frozen_input(target, monkeypatch):
    import httpx
    from integrations import local_model
    from agent.rag_state import StepUncertain
    from agent.personal_graph import install
    install()
    ids = prepare(target, '合成条件追问')
    store = Store(target)
    snapshot = memory.load(target, ids['request_id'], ids['thread_id'])['input_json']
    deadline = store.started(ids['request_id'])
    messages = [{'role':'user','content':memory.encode({'question':'合成问题', 'discussion_state':{'state':{
        'items':[{'key':'d7','available':True},{'key':'d8','available':False}]}}})}]
    sent = []; fail = [True]
    original = httpx.Client
    def handle(request):
        body = json.loads(request.content); sent.append(body)
        schema = body['format']
        assert schema['properties']['focus_keys']['items']['enum'] == ['d7']
        assert set(schema['required']) == {'relation','focus_keys','query','clarification','intent','topic','missing'}
        assert not body.get('tools')
        if fail[0]: raise httpx.ReadTimeout('Synthetic sent/result-unknown fault')
        return httpx.Response(200,json={'message':{'role':'assistant','content':memory.encode(proposal('合成问题',relation='new'))},
                                       'done':True,'done_reason':'stop','prompt_eval_count':10,'eval_count':10})
    monkeypatch.setattr(local_model,'verify_model',lambda *args:None)
    monkeypatch.setattr(httpx,'Client',lambda *a,**kw:original(*a,**dict(kw,transport=httpx.MockTransport(handle))))
    def invoke():
        return store.step(ids['request_id'],'plan:context',{'messages':messages},deadline,
                          lambda:local_model.call(target,messages,'none',False,[]))
    with pytest.raises(StepUncertain): invoke()
    with pytest.raises(StepUncertain): invoke()
    assert len(sent) == 1
    store.retry(ids['request_id']); fail[0] = False
    invoke(); invoke()
    assert len(sent) == 2
    assert Store(target).get(ids['request_id'],ids['thread_id'])['deadline'] == deadline
    assert memory.load(target,ids['request_id'],ids['thread_id'])['input_json'] == snapshot
