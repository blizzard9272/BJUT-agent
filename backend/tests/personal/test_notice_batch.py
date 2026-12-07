"""Synthetic bounded-batch service checks; no portal/model calls."""
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import pytest

HOME=Path(__file__).resolve().parents[1]
from ingestion import p33_service
from ingestion.p33_service import PersonalService

@pytest.fixture
def batch_service(tmp_path,monkeypatch):
    notices=[{'title':f'Synthetic title {i}','body':f'Synthetic body {i} '*10,
              'category':'校发通知','url':f'https://my.bjut.edu.cn/synthetic/{i}'} for i in range(3)]
    data={'notices':notices,'failures':[],'complete':True,'selected_count':3,'listed_count':30,
          'attempted_count':3,'request_count':7,'unattempted_count':0}
    service=object.__new__(PersonalService);service.home=tmp_path;service.target=tmp_path/'target'
    service._guard=threading.Lock();service._active=None
    service.client=SimpleNamespace(call=lambda action,payload,timeout:data)
    calls=[]
    monkeypatch.setattr(p33_service,'validate_portal_url',lambda value,_:value)
    monkeypatch.setattr(p33_service.store,'start_run',lambda *a:None)
    monkeypatch.setattr(p33_service.store,'finish_run',lambda *a:calls.append(('finish',a[2],a[3].copy())))
    monkeypatch.setattr(p33_service.store,'upsert_notice',lambda *a:'added')
    monkeypatch.setattr(p33_service.store,'notice_for_url',lambda target,url:{'document_id':int(url.rsplit('/',1)[1])+1})
    monkeypatch.setattr(p33_service.store,'get_notice',lambda target,ident:
                        {**notices[ident-1], 'body':notices[ident-1]['body'].strip()})
    from retrieval import search as retrieval
    monkeypatch.setattr(retrieval,'build_index',lambda target:calls.append('index') or {'status':'ready'})
    return service,data,calls

def test_multiple_reads_are_saved_and_indexed_once_with_local_receipt(batch_service):
    service,data,calls=batch_service
    result=service.import_list('校发通知',3)
    assert result['saved_count']==3 and result['batch_complete']
    assert not result['category_coverage_complete']
    assert len({row['document_id'] for row in result['documents']})==3
    assert calls.count('index')==1
    assert list((service.home/'private/capture-receipts').glob('*.json'))
    assert service.active_run() is None

def test_partial_read_still_saves_valid_items_and_records_failure(batch_service):
    service,data,calls=batch_service
    data['notices']=data['notices'][:2];data['complete']=False
    data['failures']=[{'index':2,'reason':'notice_detail_unrecognized'}]
    result=service.import_list('校发通知',3)
    assert result['saved_count']==2 and not result['batch_complete']
    assert result['failures'][0]['stage']=='read'
    assert calls.count('index')==1

def test_batch_request_refuses_url_scope_injection_and_invalid_limits_but_normalizes_legacy_category():
    from api.p33_api import NoticeBatchRequest
    from pydantic import ValidationError
    for payload in ({'limit':1},{'limit':21},{'limit':True},{'url':'https://denied.invalid'},{'category':'未识别栏目'}):
        with pytest.raises(ValidationError):NoticeBatchRequest.model_validate(payload)
    assert NoticeBatchRequest.model_validate({'category':'院部处通告'}).category == '院部处通知'

def test_explicit_local_scope_does_not_request_portal_sync():
    from security.portal_security import needs_portal
    assert not needs_portal('只根据已收录资料，比较两份校发通知的具体要求')
    assert needs_portal('不要只根据已收录资料，请查询校园通知')

def test_named_documents_are_searched_individually_and_interleaved():
    from agent.personal_graph import local_search_with_fallback
    titles=['Synthetic first notice','Synthetic second notice']
    calls=[]
    def executor(state,target,budget,name,arguments):
        title=arguments['query'];calls.append(title);ident=titles.index(title)+1
        local={f'L:{ident*10+j}':(f'L{j+1}',{'title':title,'document_id':ident,'chunk_id':ident*10+j,
                'excerpt':'Synthetic evidence','locator':'Synthetic paragraph'}) for j in range(5)}
        return {'local':local,'searched_local_queries':[title]}
    result=local_search_with_fallback(executor,{'query':f'只根据已收录资料，分别总结《{titles[0]}》和《{titles[1]}》'},None,None,{'query':'Unhelpful broad rewrite'})
    assert calls==titles
    assert [hit['document_id'] for _,hit in result['local'].values()]==[1,2,1,2,1]
    assert result['output']['subjects_matched']==2

def test_multiple_subject_format_uses_isolated_evidence_and_real_step_keys():
    import json
    from types import SimpleNamespace
    from agent import personal_graph
    from agent import rag_graph
    personal_graph.install()
    calls=[]
    def model(state,key,messages,*args,**kwargs):
        payload=json.loads(messages[1]['content']);calls.append((key,payload))
        refs=[row['key'] for row in payload['evidence']]
        value={'paragraphs':[{'text':'Synthetic supported summary','citations':[refs[0]]}],'unknowns':[]}
        if ':review:' in key:
            value['assessment']={'relevant':True,'evidence_sufficient':True,'supported':True,'essential_coverage':True,'issues':[]}
        return SimpleNamespace(tool_calls=[],content=json.dumps(value))
    workflow=SimpleNamespace(counts=lambda s:{'formatting':0},store=None,model=model)
    state={'query':'分别总结《Synthetic A》和《Synthetic B》','format_calls':0,'evidence':[
        {'document_id':1,'title':'Synthetic A','key':'L1','excerpt':'Synthetic A evidence'},
        {'document_id':2,'title':'Synthetic B','key':'L2','excerpt':'Synthetic B evidence'}]}
    rag_graph.Workflow.format(workflow,state)
    assert [key for key,_ in calls]==['format:document:0','format:review:0','format:document:1','format:review:1']
    assert [[row['key'] for row in payload['evidence']] for _,payload in calls]==[['L1'],['L1'],['L2'],['L2']]
    assert [p['citations'] for p in json.loads(state['answer'])['paragraphs']]==[['L1'],['L2']]
    assert state['format_calls']==4
