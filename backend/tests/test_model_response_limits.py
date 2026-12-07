"""Provider transport limits and content-free diagnostics, without network calls."""
from contextlib import contextmanager
from types import SimpleNamespace
import json
import time

import httpx
import pytest

from agent import rag_agent, rag_steps
from integrations.llm_client import ModelError


@pytest.mark.parametrize('domain,cloud,seconds', [('internal_personal',True,600),
    ('internal_personal',False,300),('public',True,110)])
def test_cloud_multistep_window_does_not_change_other_domains(monkeypatch,domain,cloud,seconds):
    from agent.rag_state import request_duration
    monkeypatch.setattr('security.data_domains.policy',lambda *a:{'data_domain':domain})
    monkeypatch.setattr('security.cloud_scope.configuration',lambda *a:{'version':3} if cloud else None)
    assert request_duration('synthetic.db')==seconds


@pytest.mark.parametrize('key,limit', [('intent',2048),('answer',4096),
    ('semantic_review',8192),('candidate_correct',4096),('answer_correct',4096),('plan:0',900)])
def test_stage_output_limit(key,limit):
    token=rag_steps.current_step.set({'key':key})
    try:assert rag_agent._model_output_limit()==limit
    finally:rag_steps.current_step.reset(token)


@pytest.mark.parametrize('finish,expected', [('stop',None),('length','model_output_truncated'),
    ('unexpected','model_response_invalid')])
def test_wire_limit_receipt_and_safe_diagnostics(tmp_path,monkeypatch,finish,expected):
    monkeypatch.setattr('security.data_domains.require_egress',lambda *a,**k:None)
    monkeypatch.setattr('security.cloud_scope.configuration',lambda *a:None)
    monkeypatch.setattr('core.paths.runtime_root',lambda:tmp_path)
    monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED','true')
    observed={};settled=[];uncertain=[]
    budget=SimpleNamespace(path=None,
        reserve=lambda *a,**kw:observed.update(reservation_limit=kw['max_output_tokens']) or 'receipt',
        settle=lambda rid,**kw:settled.append(kw),uncertain=lambda rid:uncertain.append(rid))
    @contextmanager
    def stream(*args,**kwargs):
        observed['wire_limit']=kwargs['json']['max_tokens']
        yield httpx.Response(200,json={'choices':[{'finish_reason':finish,
            'message':{'role':'assistant','content':'PRIVATE_ANSWER'}}],
            'usage':{'prompt_tokens':100,'completion_tokens':1500,'total_tokens':1600}},
            request=httpx.Request('POST','https://example.test'))
    @contextmanager
    def client(**kwargs):yield SimpleNamespace(stream=stream)
    monkeypatch.setattr(httpx,'Client',client)
    token=rag_steps.current_step.set({'key':'semantic_review','request_id':'parent','deadline':time.time()+60})
    try:
        settings=SimpleNamespace(model='synthetic',api_key='SECRET_CREDENTIAL',base_url='https://example.test')
        if expected:
            with pytest.raises(ModelError) as exc:rag_agent._model_call(settings,budget,[{'role':'user','content':'PRIVATE_QUESTION'}])
            assert exc.value.code==expected
        else:rag_agent._model_call(settings,budget,[{'role':'user','content':'PRIVATE_QUESTION'}])
    finally:rag_steps.current_step.reset(token)
    assert observed=={'wire_limit':8192,'reservation_limit':8192}
    assert settled==[{'input_tokens':100,'output_tokens':1500}]
    log=(tmp_path/'runtime/cloud-model-responses.jsonl').read_text()
    assert all(s not in log for s in ['PRIVATE_ANSWER','PRIVATE_QUESTION','SECRET_CREDENTIAL'])
    assert json.loads(log)['finish_reason']==(finish if finish in {'stop','length'} else 'unknown')
