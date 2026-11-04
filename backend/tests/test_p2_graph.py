"""Real PostgreSQL checkpoints/receipts; external transport is explicitly Mock."""
import json,os,time
from pathlib import Path
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
import httpx,pytest
from langgraph.checkpoint.postgres import PostgresSaver
from langchain_core.messages import AIMessage,HumanMessage,ToolMessage
from agent import rag_agent as a
from agent.rag_state import Store, StepUncertain, connect, STATE_VERSION, assert_ready
from agent.rag_graph import Workflow, new_state
from integrations.rag_langchain import wire, from_wire, ai_message, tools_for, GatewayChatModel
from persistence.rag_budget import RagBudget
from integrations.llm_client import ModelError

TARGET=os.environ.get('BJUT_P2_TEST_TARGET')
pytestmark=pytest.mark.skipif(not TARGET,reason='Requires isolated P2 real PostgreSQL target')
QUERY='P1青竹迁移核验的登记地点和核验编号是什么？'
RUN='BJUT-RAG-20261018-1'

@pytest.fixture
def context(monkeypatch):
    db=Path(TARGET).resolve();assert_ready(db)
    monkeypatch.setenv('BJUT_RAG_BUDGET_DB',str(db));monkeypatch.setenv('BJUT_RAG_RUN_ID',RUN)
    monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED','true');monkeypatch.setenv('BJUT_EMBEDDING_ENABLED','false')
    monkeypatch.setattr(a.Settings,'load',lambda:SimpleNamespace(model='mock-model',base_url='https://mock.invalid',api_key='MOCK-NOT-A-KEY'))
    store=Store(db);ids=store.create(QUERY);budget=RagBudget(db,RUN)
    return db,store,ids,budget

@pytest.fixture
def gateway(context,monkeypatch):
    sends=[];real_client=httpx.Client
    def transport(request):
        assert request.url.host=='mock.invalid'
        body=json.loads(request.content);sends.append(body)
        if body.get('tools') and not any(m['role']=='tool' for m in body['messages']):
            msg={'role':'assistant','content':None,'tool_calls':[{'id':'real-mock-tool-id','type':'function','function':{'name':'local_search','arguments':json.dumps({'query':QUERY},ensure_ascii=False)}}]};finish='tool_calls'
        else:
            msg={'role':'assistant','content':json.dumps({'paragraphs':[{'text':'登记地点为青竹楼三层，核验编号为PG1024。','citations':['L1']}],'unknowns':[]},ensure_ascii=False)};finish='stop'
        return httpx.Response(200,json={'choices':[{'message':msg,'finish_reason':finish}],'usage':{'prompt_tokens':20,'completion_tokens':10,'total_tokens':30}})
    monkeypatch.setattr(httpx,'Client',lambda *args,**kwargs:real_client(*args,**dict(kwargs,transport=httpx.MockTransport(transport))))
    return sends

def run(context,**kwargs):
    db,store,ids,budget=context
    return a.ask(QUERY,db,thread_id=ids['thread_id'],request_id=ids['request_id'],**kwargs)

def test_graph_nodes_tool_ids_usage_duplicate_reuse(context,gateway):
    db,store,ids,budget=context;before=budget.snapshot()['model_requests']
    result=run(context)
    assert result['status']=='ok',result
    assert result['sources'][0]['document_id']==9
    assert result['agent']['planning_calls']==2 and result['agent']['formatting_calls']==1
    assert [n['node'] for n in result['agent']['nodes']]==['scope','plan','tools','plan','evidence','format','validate','success']
    assert len(gateway)==3==budget.snapshot()['model_requests']-before
    assert result['usage']=={'prompt_tokens':60,'completion_tokens':30,'total_tokens':90}
    assert gateway[1]['messages'][-1]['tool_call_id']=='real-mock-tool-id'
    assert run(context)['agent']['reused_completed'] and len(gateway)==3

def test_completed_receipt_reused_after_missing_checkpoint(context,gateway,monkeypatch):
    db,store,ids,budget=context;original=store.step
    def fail_after_receipt(*args,**kwargs):
        result=original(*args,**kwargs)
        if args[1]=='plan:0':raise RuntimeError('INJECTED: durable result before checkpoint')
        return result
    flow=Workflow(db,budget,a.Settings.load(),store,ids['request_id']);deadline=store.started(ids['request_id'])
    cfg={'configurable':{'thread_id':ids['request_id']},'recursion_limit':40}
    with connect(db) as c:
        graph=flow.build(PostgresSaver(c));monkeypatch.setattr(store,'step',fail_after_receipt)
        with pytest.raises(RuntimeError,match='INJECTED'):
            graph.invoke({'data':new_state(QUERY,[],ids['request_id'],ids['thread_id'],deadline)},cfg,durability='sync')
    assert len(gateway)==1
    result=run(context)
    assert result['status']=='ok' and len(gateway)==3,result

def test_uncertain_no_auto_resend_explicit_retry_accounted(context,gateway,monkeypatch):
    db,store,ids,budget=context;original=a._model_call
    def failed(settings,budget,*args,**kwargs):
        budget.reserve('model','function_call',payload_bytes=1,max_output_tokens=1)
        raise ModelError('model_timeout')
    monkeypatch.setattr(a,'_model_call',failed)
    assert run(context)['agent']['requires_explicit_retry']
    count=budget.snapshot()['model_requests'];monkeypatch.setattr(a,'_model_call',original)
    assert run(context)['error_code']=='rag_step_uncertain'
    assert budget.snapshot()['model_requests']==count and not gateway
    assert run(context,explicit_retry=True)['status']=='ok'
    assert len(gateway)==3
    with connect(db) as c:
        rows=c.execute('SELECT r.status,a.attempt FROM p2_attempts a JOIN rag_requests r ON r.request_id=a.ledger_id WHERE a.request_id=%s AND a.step_key=%s ORDER BY a.attempt',(ids['request_id'],'plan:0')).fetchall()
    assert rows==[{'status':'uncertain','attempt':1},{'status':'settled','attempt':2}]

def test_same_thread_concurrency_refused(context):
    _,store,ids,_=context
    def competing():
        with pytest.raises(ModelError) as exc:
            with Store(store.target).lock(ids['thread_id']):pass
        return exc.value.code
    with store.lock(ids['thread_id']),ThreadPoolExecutor(1) as pool:
        assert pool.submit(competing).result()=='rag_thread_busy'

def test_different_threads_wrong_request_id(context):
    _,store,ids,_=context;other=store.create('隔离问题')
    with pytest.raises(ModelError):store.get(ids['request_id'],other['thread_id'])
    assert store.history(other['thread_id'])==[]
    with store.lock(ids['thread_id']),store.lock(other['thread_id']):pass

def test_versioned_checkpoint_and_limited_history(context,gateway):
    db,store,ids,budget=context
    assert run(context)['status']=='ok'
    with connect(db) as c:
        saved=PostgresSaver(c).get_tuple({'configurable':{'thread_id':ids['request_id']}})
        assert saved.checkpoint['channel_values']['data']['state_version']==STATE_VERSION
        assert saved.checkpoint['channel_values']['data']['rounds']==1
    assert len(Store(db).history(ids['thread_id']))==1

def test_source_consent_change_invalidates_completed_answer(context,gateway):
    db,store,ids,budget=context;assert run(context)['status']=='ok'
    with connect(db) as c:c.execute('UPDATE rag_external_approvals SET allowed=0 WHERE document_id=9')
    try:
        assert run(context)['error_code']=='sources_changed'
        assert len(gateway)==3
    finally:
        with connect(db) as c:c.execute('UPDATE rag_external_approvals SET allowed=1 WHERE document_id=9')

def test_bad_tool_args_rejected_before_execution(context):
    called=[];tools=tools_for(lambda *args:called.append(args))
    from pydantic import ValidationError
    with pytest.raises(ValidationError):tools['local_search'].invoke({'query':123,'extra':'ignored?'})
    with pytest.raises(ValidationError):tools['read_url'].invoke({})
    with pytest.raises(ValidationError):tools['local_search'].invoke({})
    assert not called

def test_no_evidence_cannot_cite_a_fake_key(context,gateway,monkeypatch):
    monkeypatch.setattr(a,'search',lambda *args:{'status':'no_results','hits':[],'retrieval_mode':'bm25'})
    assert run(context)['status']=='error'

def test_total_deadline_blocks_send(context,gateway):
    db,store,ids,budget=context
    with connect(db) as c:c.execute('UPDATE p2_requests SET deadline=%s WHERE request_id=%s',(time.time()-1,ids['request_id']))
    assert run(context)['error_code']=='rag_time_limit' and not gateway

def test_message_conversion_preserves_real_call_id(context):
    messages=[HumanMessage('q'),AIMessage('',tool_calls=[{'id':'abc','name':'local_search','args':{'query':'问题'},'type':'tool_call'}]),ToolMessage('ok',tool_call_id='abc')]
    assert wire(from_wire(wire(messages)))==wire(messages)
    with pytest.raises(ModelError):ai_message({'tool_calls':[{'id':'a','function':{'name':'local_search','arguments':'[]'}}]}, {})

def test_atomic_per_answer_cap_keeps_global_limits_off(context):
    _,store,ids,budget=context
    def reserve():
        rid=budget.reserve('firecrawl_search','mock',credits=2);budget.settle(rid,credits=2);return rid
    store.step(ids['request_id'],'mock-search-1',{},time.time()+100,reserve)
    with pytest.raises(ModelError) as error:
        store.step(ids['request_id'],'mock-search-2',{},time.time()+100,reserve)
    assert error.value.code=='rag_turn_limit'
    assert store.counts(ids['request_id'])['firecrawl_search']==1
    assert budget.snapshot()['limits_enforced'] is False

def test_five_tool_rounds_six_plans_and_one_formatter(context,monkeypatch):
    def loop(settings,budget,messages,choice='auto',*,json_mode=False,tools_enabled=True,tool_definitions=None):
        rid=budget.reserve('model','function_call',payload_bytes=1,max_output_tokens=1)
        budget.settle(rid,input_tokens=1,output_tokens=1)
        if tools_enabled:
            return {'role':'assistant','tool_calls':[{'id':'loop-'+str(len(messages)),'function':{'name':'local_search','arguments':json.dumps({'query':QUERY})}}]},'tool_calls',{}
        return {'role':'assistant','content':'{"paragraphs":[],"unknowns":[]}'},'stop',{}
    monkeypatch.setattr(a,'_model_call',loop)
    result=run(context)
    assert result['status']=='insufficient',result
    assert result['agent']['tool_rounds']==5
    assert result['agent']['planning_calls']==6
    assert result['agent']['formatting_calls']==1
    assert result['agent']['model_requests']==7

def test_source_changes_during_formatter_invalidates_result(context,gateway,monkeypatch):
    db,_,_,_=context;original=a._model_call
    def change(*args,**kwargs):
        result=original(*args,**kwargs)
        if kwargs.get('tools_enabled') is False and len(gateway)==3:
            with connect(db) as c:c.execute('UPDATE rag_external_approvals SET allowed=0 WHERE document_id=9')
        return result
    monkeypatch.setattr(a,'_model_call',change)
    try:
        result=run(context)
        assert result['error_code']=='sources_changed' and not result['sources']
    finally:
        with connect(db) as c:c.execute('UPDATE rag_external_approvals SET allowed=1 WHERE document_id=9')

def test_foreign_tool_name_never_executes(context,monkeypatch):
    def wrong(settings,budget,*args,**kwargs):
        rid=budget.reserve('model','mock');budget.settle(rid,input_tokens=1,output_tokens=1)
        return {'role':'assistant','tool_calls':[{'id':'bad','function':{'name':'shell','arguments':'{}'}}]},'tool_calls',{}
    monkeypatch.setattr(a,'_model_call',wrong)
    assert run(context)['error_code']=='rag_tool_arguments'

def test_incomplete_checkpointer_migration_is_refused(context):
    db,_,_,_=context
    with connect(db) as c:
        last=c.execute('SELECT max(v) AS v FROM checkpoint_migrations').fetchone()['v']
        c.execute('DELETE FROM checkpoint_migrations WHERE v=%s',(last,))
    try:
        with pytest.raises(RuntimeError,match='checkpoint migration incomplete'):assert_ready(db)
    finally:
        with connect(db) as c:c.execute('INSERT INTO checkpoint_migrations(v) VALUES(%s)',(last,))
    assert_ready(db)

def test_valid_draft_finishing_after_total_deadline_is_not_success(context,gateway,monkeypatch):
    original=Workflow.validate
    def late(self,state):
        original(self,state)
        state['deadline']=time.time()-1
    monkeypatch.setattr(Workflow,'validate',late)
    result=run(context)
    assert result['error_code']=='rag_time_limit' and not result['paragraphs'] and not result['sources']
    assert len(gateway)==3 and result['agent']['model_requests']==3

def test_langchain_bound_schema_reaches_the_metered_provider_payload(context,gateway):
    import copy
    definitions=copy.deepcopy(a.TOOLS)
    definitions[0]['function']['description']='BOUND_SCHEMA_FROM_LANGCHAIN'
    settings=a.Settings.load();budget=context[3];before=budget.snapshot()['model_requests']
    def call(messages,choice,json_mode,schemas):
        return a._model_call(settings,budget,messages,choice,json_mode=json_mode,tools_enabled=bool(schemas),tool_definitions=schemas)
    model=GatewayChatModel(settings.model,call).bind_tools(definitions)
    reply=model.invoke([HumanMessage('schema transport probe')])
    assert reply.tool_calls[0]['id']=='real-mock-tool-id'
    assert gateway[0]['tools'][0]['function']['description']=='BOUND_SCHEMA_FROM_LANGCHAIN'
    assert budget.snapshot()['model_requests']-before==1

