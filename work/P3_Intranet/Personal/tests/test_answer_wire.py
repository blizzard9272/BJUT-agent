"""Capture the native request with MockTransport; no model or database writes."""
import json
from contextlib import nullcontext
from pathlib import Path
import sys
import time
import httpx
import pytest

HOME=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(HOME/'app'),str(HOME.parents[2]/'backend')]
import local_model
import data_domains
from rag_steps import current_step


@pytest.mark.parametrize('personal,objective,complete,max_length,max_items',[
    (True,'recommend',False,1000,1),
    (True,'detail',False,1000,8),
    (True,'list',True,1000,8),
    (False,'recommend',False,None,None),
])
def test_native_wire_preserves_citation_and_review_bounds(tmp_path,monkeypatch,personal,objective,complete,max_length,max_items):
    config={'digest':'0'*64}
    monkeypatch.setattr(local_model,'route',lambda *_:config)
    monkeypatch.setattr(local_model,'verify_model',lambda *_:None)
    monkeypatch.setattr(local_model,'local_counts',lambda *_:[])
    monkeypatch.setattr(data_domains,'check_request',lambda *_:None)
    monkeypatch.setattr(data_domains,'policy',lambda *_:{'data_domain':'internal_personal' if personal else 'internal_simulated'})
    class Connection:
        def exec_driver_sql(self,*_):return None
    class Engine:
        def begin(self):return nullcontext(Connection())
    monkeypatch.setattr(local_model,'engine_for',lambda *_:Engine())
    captured=[]
    def handle(request):
        assert str(request.url)==local_model.ENDPOINT+'/api/chat'
        captured.append(json.loads(request.content))
        return httpx.Response(200,json={'done':True,'done_reason':'stop',
            'message':{'role':'assistant','content':'{}'},'prompt_eval_count':10,'eval_count':2})
    real=httpx.Client
    monkeypatch.setattr(httpx,'Client',lambda *a,**k:real(*a,**dict(k,transport=httpx.MockTransport(handle))))
    key='format:review:0' if personal else 'format'
    token=current_step.set({'database':str(tmp_path.resolve()),'request_id':'synthetic','key':key,'attempt':1,'deadline':time.time()+30})
    try:
        local_model.call(tmp_path,[{'role':'user','content':json.dumps({
            'task':{'objective':objective,'complete_requested':complete},'evidence':[{'key':'L1'}]})}],
            'none',True,[])
    finally:current_step.reset(token)
    assert len(captured)==1
    body=captured[0]
    if not personal:
        assert body['format']=='json'
        return
    schema=body['format'];paragraphs=schema['properties']['paragraphs']
    assert paragraphs['maxItems']==max_items
    assert paragraphs['items']['properties']['text']['maxLength']==max_length
    assert paragraphs['items']['properties']['citations']['items']['enum']==['L1']
    assert schema['additionalProperties'] is False
    assert 'scope' in schema['properties']['assessment']['required']
    assert body['truncate'] is False and body['shift'] is False
