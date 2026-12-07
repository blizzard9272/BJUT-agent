"""Real isolated PostgreSQL and explicit native Ollama MockTransport regressions."""
import json,os,time
from pathlib import Path
import httpx,pytest
from sqlalchemy.exc import IntegrityError
from security.data_domains import require_egress, space_context, policy
from integrations.local_model import route, snapshot, verify_model, ENDPOINT, MODEL
from persistence.postgres_store import engine_for
from agent.rag_state import Store, connect
from persistence.rag_budget import RagBudget
from agent import rag_agent as a

TARGET=os.environ.get('BJUT_P32_TEST_TARGET')
pytestmark=pytest.mark.skipif(not TARGET,reason='Requires separate P3.2 test PostgreSQL target')
QUERY='紫藤登记地点和核验编号是什么？'

@pytest.fixture
def ctx(monkeypatch):
    db=Path(TARGET);store=Store(db);ids=store.create(QUERY)
    monkeypatch.setenv('BJUT_RAG_BUDGET_DB',str(db));monkeypatch.setenv('BJUT_RAG_RUN_ID','BJUT-RAG-20261018-1')
    monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED','false')
    return db,store,ids

@pytest.fixture
def native(ctx,monkeypatch):
    sends=[];real=httpx.Client
    def handle(req):
        assert str(req.url).startswith(ENDPOINT+'/api/')
        if req.url.path=='/api/tags':return httpx.Response(200,json={'models':[{'name':MODEL,'digest':'0'*64}]})
        if req.url.path=='/api/show':return httpx.Response(200,json={'capabilities':['completion','tools']})
        body=json.loads(req.content);sends.append(body)
        tool=body.get('tools') and not any(m['role']=='tool' for m in body['messages'])
        message={'role':'assistant','content':''}
        if tool:message['tool_calls']=[{'function':{'name':'local_search','arguments':{'query':'紫藤'}}}]
        else:message['content']=json.dumps({'paragraphs':[{'text':'紫藤登记在**紫藤楼二层**，编号SIM3101。','citations':['L1']}],'unknowns':[]},ensure_ascii=False)
        return httpx.Response(200,json={'message':message,'done':True,'done_reason':'stop','prompt_eval_count':20,'eval_count':10})
    monkeypatch.setattr(httpx,'Client',lambda *args,**kw:real(*args,**dict(kw,transport=httpx.MockTransport(handle))))
    return sends

def ask(ctx,**kw):
    db,store,ids=ctx
    return a.ask(QUERY,db,**ids_for(ids),**kw)
def ids_for(ids):return {k:ids[k] for k in ('thread_id','request_id')}

def test_native_three_stages_tool_citations_and_cloud_zero(ctx,native):
    db,store,ids=ctx;budget=RagBudget(db,'BJUT-RAG-20261018-1').snapshot();before=snapshot(db)['requests']
    result=ask(ctx)
    assert result['status']=='ok',result
    assert result['agent']['tool_calls']==['local_search']
    assert result['model']==MODEL and result['model_called']
    assert len(native)==3==snapshot(db)['requests']-before
    assert result['agent']['local_model_requests']==3
    assert result['sources'][0]['document_id']==1000000000
    assert result['retrieval']['retrieval_mode']=='bm25'
    assert RagBudget(db,'BJUT-RAG-20261018-1').snapshot()==budget
    assert native[1]['messages'][-1]['tool_name']=='local_search'
    assert not native[0].get('format') and native[-1]['format']=='json'

def test_completed_reuse_never_regenerates(ctx,native):
    first=ask(ctx);second=ask(ctx)
    assert second['agent']['reused_completed'] and len(native)==3
    assert first['paragraphs']==second['paragraphs']

@pytest.mark.parametrize('kind',['model','embedding_document','embedding_query','firecrawl_search','firecrawl_read','web_http','trace'])
def test_cloud_guard_still_denies(ctx,kind):
    with space_context(ctx[0]),pytest.raises(a.ModelError):require_egress(kind,ctx[0])
    assert policy(ctx[0])['external_allowed'] is False

@pytest.mark.parametrize('value',["http://1.1.1.1:11435","http://localhost:11435","http://127.0.0.1:11434","http://127.0.0.1:11435/path"])
def test_database_rejects_endpoint_changes(ctx,value):
    with pytest.raises(IntegrityError),engine_for(str(ctx[0])).begin() as c:
        c.exec_driver_sql('UPDATE p32_model_route SET endpoint=%s',(value,))
    assert route(ctx[0])['endpoint']==ENDPOINT

def test_uncertain_no_auto_replay_then_explicit_retry(ctx,native,monkeypatch):
    from integrations import local_model
    original=local_model.read_limited
    def timeout(*args):raise httpx.ReadTimeout('explicit fault')
    with monkeypatch.context() as patch:
        patch.setattr(local_model,'read_limited',timeout)
        first=ask(ctx)
        assert first['agent']['requires_explicit_retry'] and first['model_called']
        second=ask(ctx)
        assert len(native)==1 and second['error_code']=='rag_step_uncertain'
    result=ask(ctx,explicit_retry=True)
    assert result['status']=='ok' and len(native)==4
    rows=[r for r in snapshot(ctx[0])['calls'] if r['request_id']==ctx[2]['request_id']]
    assert [r['status'] for r in rows]==['uncertain','settled','settled','settled']

def test_redirect_not_followed(ctx,native,monkeypatch):
    real=httpx.Client
    # Native fixture factory already wraps a MockTransport; replace with original class.
    real=__import__('httpx._client',fromlist=['Client']).Client
    requests=[]
    def redirect(req):requests.append(str(req.url));return httpx.Response(302,headers={'Location':'https://example.com'})
    monkeypatch.setattr(httpx,'Client',lambda *args,**kw:real(*args,**dict(kw,transport=httpx.MockTransport(redirect))))
    with pytest.raises(a.ModelError):verify_model(route(ctx[0]))
    assert requests==[ENDPOINT+'/api/tags']

def test_native_multiple_searches_execute_serially(ctx,native,monkeypatch):
    from integrations import local_model
    original=local_model.call
    def multiple(*args,**kw):
        msg,finish,usage=original(*args,**kw)
        if msg.get('tool_calls'):
            msg['tool_calls'].append({'id':msg['tool_calls'][0]['id']+'_second','type':'function',
                'function':{'name':'local_search','arguments':json.dumps({'query':'银杏'},ensure_ascii=False)}})
        return msg,finish,usage
    monkeypatch.setattr(local_model,'call',multiple)
    result=ask(ctx)
    assert result['status']=='ok',result
    assert result['agent']['tool_calls']==['local_search','local_search']
    with connect(ctx[0]) as c:
        assert c.execute("SELECT count(*) AS n FROM p2_steps WHERE request_id=%s AND step_key LIKE 'tool:%%'",(ctx[2]['request_id'],)).fetchone()['n']==2

def test_local_pool_raw_autocommit_cannot_bypass_transaction(ctx):
    from persistence.storage import connect as legacy
    from contextlib import closing
    with closing(legacy(ctx[0])) as c:c.execute('SELECT 1')
    engine=engine_for(str(ctx[0]))
    with pytest.raises(RuntimeError),engine.begin() as c:
        c.exec_driver_sql("INSERT INTO p2_events(request_id,node,status,elapsed_ms,detail_json,created_at) VALUES(%s,'pool-rollback','ok',0,'{}',%s)",(ctx[2]['request_id'],time.time()))
        raise RuntimeError('force rollback')
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM p2_events WHERE request_id=%s AND node='pool-rollback'",(ctx[2]['request_id'],)).scalar_one()==0
