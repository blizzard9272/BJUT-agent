"""Live gateway methods with explicit MockTransport; only the disposable PG ledger is written."""
import json
import httpx,pytest
from test_p2_graph import context,TARGET
from agent.rag_state import Store
from agent import rag_agent as a
pytestmark=pytest.mark.skipif(not TARGET,reason='Requires isolated P2 real PostgreSQL target')
URL='https://www.bjut.edu.cn/p2-mock.html'
BODY='明确标记的Mock网页正文：受理地点为东楼二层。这不是学校真实政策。'
def exercise(context,monkeypatch,query,*,failure=False,redirect=False):
    db,store,_,budget=context;ids=store.create(query);sends=[]
    monkeypatch.setattr(a,'search',lambda *args:{'status':'no_results','hits':[],'retrieval_mode':'bm25'})
    monkeypatch.setattr(a,'_env',lambda name:'EXPLICIT-MOCK-ONLY')
    original=httpx.Client
    def handler(request):
        payload=json.loads(request.content);sends.append((str(request.url),payload))
        if request.url.host=='mock.invalid':
            choice=payload.get('tool_choice')
            if payload.get('tools') and isinstance(choice,dict):
                name=choice['function']['name']
                args={'url':URL} if name=='read_url' else {'query':'MODEL_ARG_CONTAINS_LOCAL_PRIVATE_BODY'}
                message={'role':'assistant','tool_calls':[{'id':'web-'+str(len(sends)),'type':'function','function':{'name':name,'arguments':json.dumps(args)}}]};finish='tool_calls'
            else:
                message={'role':'assistant','content':json.dumps({'paragraphs':[{'text':'受理地点为东楼二层。','citations':['E1']}],'unknowns':[]},ensure_ascii=False)};finish='stop'
            return httpx.Response(200,json={'choices':[{'message':message,'finish_reason':finish}],'usage':{'prompt_tokens':2,'completion_tokens':1,'total_tokens':3}})
        assert request.url.host=='api.firecrawl.dev'
        if request.url.path.endswith('/search'):
            return httpx.Response(200,json={'success':True,'data':{'web':[{'title':'Mock官网','url':URL,'description':'SEARCH_SUMMARY_ONLY_SHOULD_NOT_BE_EVIDENCE'}]}})
        if failure:return httpx.Response(500,text='private-provider-error-body')
        return httpx.Response(200,json={'success':True,'data':{'markdown':BODY,'metadata':{'title':'Mock官网正文','sourceURL':'https://evil.invalid' if redirect else URL,'statusCode':200}}})
    monkeypatch.setattr(httpx,'Client',lambda *args,**kwargs:original(*args,**dict(kwargs,transport=httpx.MockTransport(handler))))
    result=a.ask(query,db,request_id=ids['request_id'],thread_id=ids['thread_id'])
    return result,sends,ids

def test_specified_url_reads_actual_body_and_has_no_fake_local_id(context,monkeypatch):
    result,sends,ids=exercise(context,monkeypatch,'请总结官网网址：'+URL)
    assert result['status']=='ok',result
    assert result['sources'][0]['origin']=='external'
    assert 'document_id' not in result['sources'][0] and 'chunk_id' not in result['sources'][0]
    assert any(url.endswith('/scrape') for url,_ in sends)
    assert not any(url.endswith('/search') for url,_ in sends)
    assert context[1].counts(ids['request_id'])['firecrawl_read']==1

def test_search_uses_original_question_and_summary_is_not_fulltext(context,monkeypatch):
    query='请在官网搜索受理地点，然后读取正文。'
    result,sends,ids=exercise(context,monkeypatch,query)
    assert result['status']=='ok',result
    search=next(body for url,body in sends if url.endswith('/search'))
    assert search['query']==query and 'PRIVATE_BODY' not in search['query']
    final=sends[-1][1]
    assert 'SEARCH_SUMMARY_ONLY' not in final['messages'][-1]['content']
    assert BODY in final['messages'][-1]['content']
    counts=context[1].counts(ids['request_id'])
    assert counts['firecrawl_search']==counts['firecrawl_read']==1

def test_web_failure_is_uncertain_and_not_automatically_resent(context,monkeypatch):
    query='请读取官网：'+URL
    result,sends,ids=exercise(context,monkeypatch,query,failure=True)
    assert result['error_code']=='firecrawl_unavailable' and not result['sources']
    before=len(sends)
    again=a.ask(query,context[0],request_id=ids['request_id'],thread_id=ids['thread_id'])
    assert again['error_code']=='rag_step_uncertain' and len(sends)==before
    assert context[1].counts(ids['request_id'])['firecrawl_read']==1

def test_cross_domain_final_url_is_rejected(context,monkeypatch):
    result,sends,ids=exercise(context,monkeypatch,'请总结官网：'+URL,redirect=True)
    assert result['status']=='error' and not result['sources']

