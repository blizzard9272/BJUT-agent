"""Simulated pre-send and wire failures, separate from the real trial ledger."""
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock
import json
import pytest
import httpx
from integrations.llm_client import ModelError, Settings
from security import cloud_scope as scope


@pytest.mark.parametrize('source,expected',[('local_file','file-key'),('process_environment','environment-key')])
def test_credential_source_is_explicit_and_never_silently_falls_back(monkeypatch,tmp_path,source,expected):
    path=tmp_path/'local.env'
    path.write_text('DASHSCOPE_API_KEY=file-key\nBJUT_MODEL=deepseek-v4.1-flash\n'
                    'BJUT_MODEL_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1\nBJUT_MODEL_REGION=cn-beijing\n')
    monkeypatch.setenv('BJUT_ENV_FILE',str(path));monkeypatch.setenv('DASHSCOPE_API_KEY','environment-key')
    cfg={'credential_source':source,'model':'deepseek-v4.1-flash',
         'base_url':'https://dashscope.aliyuncs.com/compatible-mode/v1','region':'cn-beijing'}
    monkeypatch.setattr(scope,'configuration',lambda t:cfg)
    assert scope.settings('target').api_key==expected
    if source=='process_environment':
        monkeypatch.delenv('DASHSCOPE_API_KEY')
        with pytest.raises(ModelError) as error:scope.settings('target')
        assert error.value.code=='model_not_configured'
    else:
        path.write_text(path.read_text().replace('DASHSCOPE_API_KEY=file-key','DASHSCOPE_API_KEY='))
        with pytest.raises(ModelError) as error:scope.settings('target')
        assert error.value.code=='model_not_configured'


def test_document_permission_binds_fingerprint_space_and_enabled(monkeypatch):
    monkeypatch.setattr(scope,'configuration',lambda t:{'space_id':'a','documents':{'1':'f'}})
    doc={'id':1,'content_fingerprint':'f','enabled':True}
    assert scope.document_allowed('target',doc)
    for change in ({'id':2},{'content_fingerprint':'old'},{'enabled':False},{'space_id':'b'}):
        assert not scope.document_allowed('target',doc|change)


def test_forbidden_material_rejected_without_transport(monkeypatch):
    from persistence import storage
    monkeypatch.setattr(scope,'configuration',lambda t:{'space_id':'a','documents':{'1':'f'}})
    docs=[{'id':1,'title':'public','body':'allowed text','content_fingerprint':'f','enabled':True},
          {'id':2,'title':'forbidden synthetic','body':'DENIED_MATERIAL_SENTINEL_123456789','content_fingerprint':'b','enabled':True}]
    monkeypatch.setattr(storage,'list_document_bodies',lambda t:docs)
    monkeypatch.setattr(storage,'get_document',lambda t,i:docs[i-1])
    scope.validate_payload('target',[{'content':'allowed text'}])
    for value in (docs[1]['title'],docs[1]['body'],docs[1]['body'][12:36]):
        with pytest.raises(ModelError) as error:
            scope.validate_payload('target',[{'content':value}])
        assert error.value.code=='cloud_material_denied'


def test_shared_body_boilerplate_does_not_grant_distinct_forbidden_content(monkeypatch):
    from persistence import storage
    monkeypatch.setattr(scope,'configuration',lambda t:{'space_id':'a','documents':{'1':'f'}})
    shared='SYNTHETIC_SHARED_NOTICE_HEADING_123456'
    docs=[{'id':1,'title':'approved','body':shared+' permitted body','content_fingerprint':'f','enabled':True},
          {'id':2,'title':'unapproved','body':shared+' DENIED_UNIQUE_BODY_SENTINEL_987654321','content_fingerprint':'b','enabled':True}]
    monkeypatch.setattr(storage,'list_document_bodies',lambda t:docs)
    monkeypatch.setattr(storage,'get_document',lambda t,i:docs[i-1])
    scope.validate_payload('target',[{'content':docs[0]['body']}])
    for value in (docs[1]['body'], 'DENIED_UNIQUE_BODY_SENTINEL_987654321',docs[1]['title']):
        with pytest.raises(ModelError):scope.validate_payload('target',[{'content':value}])
    assert not scope.document_allowed('target',docs[1])


@pytest.mark.parametrize('nested',[False,True])
@pytest.mark.parametrize('separator',['\n','\r\n','\t','"'])
def test_forbidden_real_string_values_checked_before_json_escaping(monkeypatch,nested,separator):
    from persistence import storage
    monkeypatch.setattr(scope,'configuration',lambda t:{'space_id':'a','documents':{'1':'f'}})
    denied='DENIED_FIRST_PART'+separator+'DENIED_SECOND_PART_123456789'
    docs=[{'id':1,'title':'approved','body':'permitted text','content_fingerprint':'f','enabled':True},
          {'id':2,'title':'unapproved','body':denied,'content_fingerprint':'b','enabled':True}]
    monkeypatch.setattr(storage,'list_document_bodies',lambda t:docs)
    monkeypatch.setattr(storage,'get_document',lambda t,i:docs[i-1])
    value={'content':denied}
    if nested:value={'content':json.dumps(value,ensure_ascii=False)}
    with pytest.raises(ModelError) as error:scope.validate_payload('target',[value])
    assert error.value.code=='cloud_material_denied'


def test_capability_cannot_be_used_outside_bound_step(monkeypatch):
    from agent.rag_steps import current_step
    token=current_step.set(None)
    try:
        with pytest.raises(ModelError) as error:
            with scope.approved_send(Path('x'),[]):pass
        assert error.value.code=='cloud_scope_denied'
    finally:current_step.reset(token)
    assert scope.capability.get() is None


def test_shared_title_does_not_authorize_old_or_forbidden_body(monkeypatch):
    from persistence import storage
    monkeypatch.setattr(scope,'configuration',lambda t:{'space_id':'a','documents':{'1':'new'}})
    docs=[{'id':1,'title':'同名公开资料','body':'授权版本的新地点为丙楼818室。','content_fingerprint':'new','enabled':True},
          {'id':2,'title':'同名公开资料','body':'禁止版本正文 OLD_PRIVATE_VERSION_SENTINEL_98231','content_fingerprint':'old','enabled':True}]
    monkeypatch.setattr(storage,'list_document_bodies',lambda t:docs)
    monkeypatch.setattr(storage,'get_document',lambda t,i:docs[i-1])
    scope.validate_payload('target',[docs[0]['title'],docs[0]['body']])
    with pytest.raises(ModelError):scope.validate_payload('target',[docs[1]['body']])


def test_bulk_payload_scan_still_checks_disabled_forbidden_documents(monkeypatch,tmp_path):
    from contextlib import closing
    from persistence import storage
    target=tmp_path/'payload.sqlite3';storage.init_db(target)
    with closing(storage.connect(target)) as c,c:
        for ident,enabled,body in [(1,1,'已授权的合成正文'),(2,0,'DISABLED_PRIVATE_BODY_SENTINEL_0123456789')]:
            c.execute('''INSERT INTO documents(id,title,body,source_kind,url,collected_at,
                content_fingerprint,enabled) VALUES(?,?,?,'web',?,'2026-11-08',?,?)''',
                (ident,'synthetic-'+str(ident),body,'https://www.bjut.edu.cn/'+str(ident),'f'+str(ident),enabled))
    monkeypatch.setattr(scope,'configuration',lambda _:{'space_id':'a','documents':{'1':'f1'}})
    assert {x['id'] for x in storage.list_document_bodies(target)}=={1,2}
    scope.validate_payload(target,['已授权的合成正文'])
    with pytest.raises(ModelError) as error:
        scope.validate_payload(target,['DISABLED_PRIVATE_BODY_SENTINEL_0123456789'])
    assert error.value.code=='cloud_material_denied'


def test_capability_cleans_up_on_failure(monkeypatch,tmp_path):
    from agent.rag_steps import current_step
    target=tmp_path/'target'
    monkeypatch.setattr(scope,'check_request',lambda *a:None)
    monkeypatch.setattr(scope,'validate_payload',lambda *a:{'nonce':'n'})
    token=current_step.set({'database':str(target),'request_id':'r'})
    try:
        with pytest.raises(RuntimeError):
            with scope.approved_send(target,[]):
                assert scope.capability.get()==(str(target.resolve()),'n')
                raise RuntimeError()
        assert scope.capability.get() is None
    finally:current_step.reset(token)


def test_model_capability_does_not_allow_other_domains_or_egress(monkeypatch,tmp_path):
    from security import data_domains
    target=tmp_path/'a';other=tmp_path/'b'
    domain={'space_id':'s','data_domain':'internal_personal','external_allowed':False}
    monkeypatch.setattr(data_domains,'policy',lambda t:domain)
    monkeypatch.setattr(data_domains,'record_denial',lambda *a:None)
    monkeypatch.setattr(scope,'configuration',lambda t:{'nonce':'n'})
    with pytest.raises(ModelError):data_domains.require_egress('model',target)
    token=scope.capability.set((str(target.resolve()),'n'))
    try:
        data_domains.require_egress('model',target)
        for kind in ('embedding_query','embedding_document','firecrawl_read','firecrawl_search','web_http','trace'):
            with pytest.raises(ModelError):data_domains.require_egress(kind,target)
        with pytest.raises(ModelError):data_domains.require_egress('model',other)
    finally:scope.capability.reset(token)
    assert domain['external_allowed'] is False


def test_invalid_or_different_target_policy_fails_closed(monkeypatch,tmp_path):
    policy=tmp_path/'policy.json'
    monkeypatch.setenv('BJUT_CLOUD_POLICY_FILE',str(policy))
    for value in ('{}','not-json',json.dumps({'version':1,'target':str(tmp_path/'other')})):
        policy.write_text(value)
        with pytest.raises(ModelError) as error:scope.configuration(tmp_path/'target')
        assert error.value.code=='cloud_scope_denied'


def test_cloud_transport_denies_local_generation_and_unapproved_http(tmp_path):
    import os,subprocess,sys
    code='''
import socket,httpx
from pathlib import Path
from security.personal_network import install
from security.cloud_scope import capability
from integrations.llm_client import ModelError
httpx.HTTPTransport.handle_request=lambda self,request:httpx.Response(200,request=request)
install(Path(__import__('sys').argv[1]),database_port=55585,collector_port=18116,
        cloud_endpoint='https://dashscope.aliyuncs.com/compatible-mode/v1')
def denied(fn):
    try:fn()
    except ModelError:return
    raise AssertionError('unexpected_allow')
with httpx.Client(trust_env=False) as c:
    denied(lambda:c.post('https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions'))
    token=capability.set(('synthetic-target','nonce'))
    try:
        assert c.post('https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions').status_code==200
        denied(lambda:c.get('https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions'))
        denied(lambda:c.post('https://example.com/chat/completions'))
        denied(lambda:c.post('http://127.0.0.1:11435/api/chat'))
        denied(lambda:socket.socket().connect(('127.0.0.1',11435)))
    finally:capability.reset(token)
'''
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
    result=subprocess.run([sys.executable,'-c',code,str(tmp_path/'network.jsonl')],env=env,capture_output=True,timeout=20)
    assert result.returncode==0,result.stderr.decode(errors='replace')


@pytest.mark.parametrize('cloud',[True,False])
def test_project_entry_does_not_inherit_wrong_model_mode(tmp_path,cloud):
    import os,subprocess,sys,shutil
    shell=shutil.which('powershell')
    if not shell:pytest.skip('Windows PowerShell required')
    fake=tmp_path/'core';fake.mkdir();(fake/'__init__.py').write_text('')
    marker=tmp_path/'result.json'
    (fake/'launcher.py').write_text('import os,json\nfrom pathlib import Path\nPath('+repr(str(marker))+').write_text(json.dumps({"cloud":bool(os.environ.get("BJUT_CLOUD_POLICY_FILE"))}))\n')
    cfg={'BJUT_PYTHON':sys.executable,'BJUT_SOURCE_ROOT':str(tmp_path)}
    if cloud:cfg['BJUT_CLOUD_POLICY_FILE']=str(tmp_path/'synthetic-policy.json')
    config=tmp_path/'config.json';config.write_text(json.dumps(cfg))
    env=dict(os.environ,PYTHONPATH=str(tmp_path),BJUT_CLOUD_POLICY_FILE='previous-cloud-policy')
    result=subprocess.run([shell,'-NoProfile','-ExecutionPolicy','Bypass','-File',str(Path(__file__).resolve().parents[2]/'scripts/project.ps1'),
        '-Action','start' if cloud else 'status','-Config',str(config)],env=env,capture_output=True,timeout=25)
    assert result.returncode==0,result.stderr.decode(errors='replace')
    assert json.loads(marker.read_text())['cloud'] is cloud


@pytest.mark.parametrize('status,expected',[(401,'model_auth_failed'),(403,'model_access_denied'),(429,'model_rate_limited'),(500,'model_unavailable'),(200,'model_response_invalid')])
def test_cloud_wire_errors_do_not_retry_or_leak(monkeypatch,status,expected):
    from agent import rag_agent
    from security import data_domains
    monkeypatch.setattr(data_domains,'require_egress',lambda *a,**k:None)
    monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED','true')
    sent=[]
    def handler(request):
        sent.append(request)
        return httpx.Response(status,json={'secret_provider_body':'do not show'})
    original=httpx.Client
    monkeypatch.setattr(rag_agent.httpx,'Client',lambda **kw:original(**(kw|{'transport':httpx.MockTransport(handler)})))
    budget=Mock();budget.path=None;budget.reserve.return_value='reservation'
    with pytest.raises(ModelError) as error:
        rag_agent._model_call(Settings('synthetic-key'),budget,[{'role':'user','content':'public'}])
    assert error.value.code==expected
    assert 'secret_provider_body' not in str(error.value)
    assert len(sent)==1
    budget.uncertain.assert_called_once_with('reservation')


def test_timeout_is_uncertain_and_not_retried(monkeypatch):
    from agent import rag_agent
    from security import data_domains
    monkeypatch.setattr(data_domains,'require_egress',lambda *a,**k:None)
    monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED','true')
    sent=[]
    def handler(request):
        sent.append(1);raise httpx.ReadTimeout('synthetic-secret',request=request)
    original=httpx.Client
    monkeypatch.setattr(rag_agent.httpx,'Client',lambda **kw:original(**(kw|{'transport':httpx.MockTransport(handler)})))
    budget=Mock();budget.path=None;budget.reserve.return_value='r'
    with pytest.raises(ModelError) as error:
        rag_agent._model_call(Settings('synthetic-key'),budget,[])
    assert error.value.code=='model_timeout' and len(sent)==1
    assert 'synthetic-secret' not in str(error.value)
    budget.uncertain.assert_called_once()


def test_free_tier_exhaustion_has_specific_actionable_error(monkeypatch):
    from agent import rag_agent
    from security import data_domains
    monkeypatch.setattr(data_domains,'require_egress',lambda *a,**k:None)
    monkeypatch.setattr(scope,'record_provider_failure',lambda *a:'AllocationQuota.FreeTierOnly')
    monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED','true')
    original=httpx.Client
    transport=httpx.MockTransport(lambda r:httpx.Response(403,json={'error':{'code':'AllocationQuota.FreeTierOnly'}}))
    monkeypatch.setattr(rag_agent.httpx,'Client',lambda **kw:original(**(kw|{'transport':transport})))
    budget=Mock();budget.path=None;budget.reserve.return_value='r'
    with pytest.raises(ModelError) as error:rag_agent._model_call(Settings('synthetic-key'),budget,[])
    assert error.value.code=='model_free_tier_exhausted'
    budget.uncertain.assert_called_once_with('r')
