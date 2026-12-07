"""Managed registration is an additional gate, never a replacement for consent."""
import hashlib,json
from pathlib import Path
import pytest
from security.cloud_scope import validate_policy_shape
from security.cloud_embedding import authorization_hash

@pytest.fixture
def policy(tmp_path):
    return {'version':2,'deployment':'managed_local','batch_id':'CLOUD-DAILY-unit','target':str(tmp_path/'test.pg.json'),'space_id':'synthetic',
        'nonce':'synthetic','policy_revision':1,'data_class':'explicit_authorized','documents':{'2':'a'*64},
        'purposes':dict.fromkeys(['document','query','context','history'],True),'max_calls':30,
        'model':'deepseek-v4-pro-0813','base_url':'https://dashscope.aliyuncs.com/compatible-mode/v1','region':'cn-beijing',
        'input_yuan_per_million':'9','output_yuan_per_million':'27',
        'embedding':{'provider':'bailian','model':'text-embedding-v4','dimensions':1024,'region':'cn-beijing','base_url':'https://dashscope.aliyuncs.com/api/v1'},
        'batch_limits':{'max_embedding_requests':16,'max_embedding_items':32,'max_embedding_token_upper_bound':60000,'max_cost_yuan':'5'}}

@pytest.mark.parametrize('case',['low_price','nan_price','negative_cost','nan_cost','bool_requests','wrong_purpose','wrong_model','wrong_provider','wrong_dimensions','wrong_region'])
def test_malformed_operator_policy_is_refused(policy,case):
    if case=='low_price':policy['input_yuan_per_million']='0'
    if case=='nan_price':policy['output_yuan_per_million']='NaN'
    if case=='negative_cost':policy['batch_limits']['max_cost_yuan']='-1'
    if case=='nan_cost':policy['batch_limits']['max_cost_yuan']='NaN'
    if case=='bool_requests':policy['batch_limits']['max_embedding_requests']=True
    if case=='wrong_purpose':policy['purposes']['history']='yes'
    if case=='wrong_model':policy['model']='implicit-default'
    if case=='wrong_provider':policy['embedding']['provider']='other'
    if case=='wrong_dimensions':policy['embedding']['dimensions']=768
    if case=='wrong_region':policy['embedding']['region']='cn-shanghai'
    with pytest.raises(Exception):validate_policy_shape(policy,Path(policy['target']),managed=True)

def test_managed_marker_is_bound_but_legacy_policy_hash_is_unchanged(policy):
    names=('batch_id','space_id','nonce','documents','queries','embedding','model','base_url','region','max_calls','batch_limits',
           'input_yuan_per_million','output_yuan_per_million','version','target','data_class','policy_revision','purposes')
    managed=authorization_hash(policy);legacy=dict(policy);legacy.pop('deployment')
    expected=hashlib.sha256(json.dumps({k:legacy.get(k) for k in names},ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    assert authorization_hash(legacy)==expected and managed!=expected
    validate_policy_shape(policy,Path(policy['target']),managed=True)

@pytest.mark.parametrize('value',['token=synthetic-secret','令牌：synthetic-secret',{'令牌':'synthetic-secret'},{'client_secret':'synthetic-secret'}])
def test_explicit_credential_assignments_are_not_free_form_questions(value):
    from security.credential_payload import check
    from integrations.llm_client import ModelError
    with pytest.raises(ModelError):check(value)

def test_managed_provider_errors_do_not_log_echoed_source_text(monkeypatch,tmp_path):
    import httpx
    from types import SimpleNamespace
    from security import cloud_scope
    from core import paths
    (tmp_path/'runtime').mkdir()
    monkeypatch.setattr(paths,'runtime_root',lambda:tmp_path)
    monkeypatch.setattr(cloud_scope,'configuration',lambda t:{'deployment':'managed_local'})
    monkeypatch.setattr(cloud_scope,'settings',lambda t:SimpleNamespace(api_key='synthetic-key'))
    response=httpx.Response(400,json={'error':{'code':'InvalidParameter','message':'PRIVATE_SOURCE_ECHO_9021'}})
    cloud_scope.record_provider_failure('synthetic',response)
    text=(tmp_path/'runtime/cloud-provider-status.jsonl').read_text('utf-8')
    assert 'PRIVATE_SOURCE_ECHO_9021' not in text and 'InvalidParameter' in text

def test_database_only_prestart_never_touches_local_model(monkeypatch):
    import importlib.util,sys
    root=Path(__file__).resolve().parents[2]
    spec=importlib.util.spec_from_file_location('local_services_test',root/'scripts/ops/local_services.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    seen=[]
    monkeypatch.setattr(module,'load',lambda p:{'database':'synthetic'})
    monkeypatch.setattr(module,'database',lambda p:seen.append('database'))
    monkeypatch.setattr(module,'model',lambda p:pytest.fail('cloud startup must not start a local model'))
    monkeypatch.setattr(sys,'argv',['local_services','database','--config','synthetic.local.json'])
    module.main();assert seen==['database']
