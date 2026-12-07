"""Offline cloud retrieval contracts; synthetic vectors are not quality evidence."""
from dataclasses import replace
from pathlib import Path
import json
from unittest.mock import Mock
import httpx
import pytest

from integrations.embedding_client import EmbeddingClient,EmbeddingSettings,EmbeddingError
from integrations.llm_client import ModelError
from security import cloud_embedding as scope


def test_namespaces_separate_space_source_model_dimension_and_role():
    base=EmbeddingSettings(api_key='synthetic',enabled=True,space_id='one',source_scope='body-one')
    namespaces={base.namespace(),replace(base,space_id='two').namespace(),replace(base,source_scope='body-two').namespace(),
                replace(base,model='another').namespace(),replace(base,dimensions=768).namespace()}
    assert len(namespaces)==5
    assert 'synthetic' not in base.namespace()
    assert json.loads(base.namespace())[:3]==['bailian-dense-v1','text-embedding-v4',1024]


def test_authorization_hash_binds_all_cost_and_data_scope_fields():
    cfg={'batch_id':'batch','space_id':'s','nonce':'n','documents':{'1':'fingerprint'},'queries':['q'],
         'model':'deepseek-v4-pro-0813','embedding':{'model':'text-embedding-v4','dimensions':1024},
         'max_calls':30,'batch_limits':{'max_cost_yuan':'5'}}
    initial=scope.authorization_hash(cfg)
    for key,value in [('documents',{'2':'fingerprint'}),('queries',['other']),('max_calls',31),
                      ('batch_limits',{'max_cost_yuan':'6'}),('model','other'),('space_id','other')]:
        assert scope.authorization_hash(cfg|{key:value})!=initial
    assert scope.authorization_hash(cfg|{'retrieval_mode':'bm25'})==initial


def test_scoped_client_requires_target_before_transport():
    client=EmbeddingClient(EmbeddingSettings(api_key='synthetic',enabled=True,space_id='s'))
    with pytest.raises(EmbeddingError) as error:client.embed(['public'],text_type='query')
    assert error.value.code=='embedding_scope_missing'


def test_embedding_capability_cannot_authorize_model_or_other_role(monkeypatch,tmp_path):
    target=tmp_path/'t'
    monkeypatch.setattr(scope,'configuration',lambda t:{'nonce':'n'})
    monkeypatch.setattr(scope,'require_authorization',lambda t:{'nonce':'n'})
    token=scope.capability.set({'target':str(target.resolve()),'nonce':'n','kind':'embedding_query'})
    try:
        assert scope.permits(target,'embedding_query')
        for kind in ('model','embedding_document','firecrawl_search','trace'):assert not scope.permits(target,kind)
        assert not scope.permits(tmp_path/'other','embedding_query')
    finally:scope.capability.reset(token)


@pytest.mark.parametrize('status,code',[(401,'embedding_auth_failed'),(403,'embedding_access_denied'),
                                     (429,'embedding_rate_limited'),(500,'embedding_unavailable')])
def test_provider_failure_single_send_unknown_usage_is_preserved(monkeypatch,status,code):
    from security import data_domains
    from integrations import embedding_client
    monkeypatch.setattr(data_domains,'require_egress',lambda *a,**k:None)
    monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED','true')
    budget=Mock();budget.reserve.return_value='reserved'
    monkeypatch.setattr(embedding_client,'_rag_budget',lambda *a:budget)
    sent=[]
    def respond(request):sent.append(1);return httpx.Response(status,text='synthetic-private-provider-error')
    client=EmbeddingClient(EmbeddingSettings(api_key='synthetic-secret',enabled=True),httpx.MockTransport(respond))
    with pytest.raises(EmbeddingError) as error:client.embed(['public'],text_type='query')
    assert error.value.code==code and len(sent)==1
    assert 'synthetic-private-provider-error' not in str(error.value)
    budget.uncertain.assert_called_once_with('reserved')


def test_document_role_accepts_only_current_exact_whitelisted_chunks(monkeypatch):
    from retrieval import search,vector_cache
    from security import cloud_scope
    cfg={'documents':{'1':'f'},'queries':['approved query']}
    settings=EmbeddingSettings(api_key='synthetic',enabled=True)
    monkeypatch.setattr(scope,'require_authorization',lambda t:cfg)
    monkeypatch.setattr(scope,'settings_for',lambda t:settings)
    monkeypatch.setattr(cloud_scope,'validate_payload',lambda *a:None)
    monkeypatch.setattr(cloud_scope,'document_allowed',lambda t,d,**kw:d['id']==1)
    doc={1:{'id':1},2:{'id':2}}
    rows=[{'document_id':1,'body':'allowed full body'},{'document_id':2,'body':'DENIED'}]
    monkeypatch.setattr(search,'load_snapshot',lambda t:({},doc,rows,[]))
    monkeypatch.setattr(vector_cache,'chunk_text',lambda r,d:r['body'])
    scope.validate_payload('target',['allowed full body'],'document',settings)
    scope.validate_payload('target',['approved query'],'query',settings)
    for texts,kind in [(['DENIED'],'document'),(['allowed full'],'document'),(['other question'],'query')]:
        with pytest.raises(EmbeddingError) as error:scope.validate_payload('target',texts,kind,settings)
        assert error.value.code=='embedding_material_denied'


def test_missing_authorization_never_sets_capability(monkeypatch):
    monkeypatch.setattr(scope,'require_authorization',lambda t:(_ for _ in ()).throw(ModelError('cloud_batch_authorization_required')))
    with pytest.raises(EmbeddingError) as error:
        with scope.approved_send('target',['public'],'query',EmbeddingSettings()):pass
    assert error.value.code=='cloud_batch_authorization_required' and scope.capability.get() is None
