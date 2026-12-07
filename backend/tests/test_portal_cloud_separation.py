"""Independent collection capability and final credential-boundary contracts."""
import json
import pytest
from security.portal_runtime import configuration,bridge_request
from security.credential_payload import check
from integrations.llm_client import ModelError
from integrations.portal_client import PortalClient,PortalError

def test_cloud_portal_defaults_deny_and_explicit_options_do_not_enable_scheduler():
    assert configuration({},cloud_mode=True)=={'enabled':False,'manage_process':False,'automatic_sync':False}
    assert configuration({},cloud_mode=False)['enabled']
    value={'enabled':True,'manage_process':False,'automatic_sync':False}
    assert configuration({'portal_access':value},cloud_mode=True)==value
    for invalid in ({'enabled':True},{'enabled':False,'manage_process':True,'automatic_sync':False},value|{'enabled':'yes'}):
        with pytest.raises(ValueError):configuration({'portal_access':invalid},cloud_mode=True)

@pytest.mark.parametrize('value',[
    'Cookie: session=synthetic', 'Bearer synthetic-token', 'password=synthetic',
    {'cookie':'synthetic'}, {'storage_state':{'cookies':[{'value':'synthetic'}]}},
    [{'role':'user','content':json.dumps({'result':{'password':'synthetic'}})}],
])
def test_credentials_rejected_even_in_nested_serialized_context(value):
    with pytest.raises(ModelError) as e:check(value)
    assert e.value.code=='cloud_material_denied'

def test_credential_filter_is_not_a_permission_grant():
    check('如何修改密码？')
    check({'question':'这项活动的时间是什么？','evidence':[]})
    with pytest.raises(ModelError):check('here is a synthetic-known-credential',secret='synthetic-known-credential')

def test_attachment_parent_version_is_required_even_with_explicit_child_fingerprint(monkeypatch):
    from security import cloud_scope
    from persistence import asset_store
    monkeypatch.setattr(cloud_scope,'configuration',lambda t:{'version':2,'space_id':'s','documents':{'9':'current-child'}})
    def stale(*args):raise ValueError('asset_parent_changed')
    monkeypatch.setattr(asset_store,'validate_child',stale)
    assert not cloud_scope.document_allowed('synthetic',{'id':9,'enabled':True,'content_fingerprint':'current-child'})

def test_plain_local_collector_token_is_never_a_model_question(tmp_path,monkeypatch):
    from security import cloud_scope
    from types import SimpleNamespace
    (tmp_path/'private').mkdir();(tmp_path/'private/collector.token').write_text('synthetic-bridge-token-value',encoding='ascii')
    monkeypatch.setenv('BJUT_RUNTIME_ROOT',str(tmp_path))
    monkeypatch.setattr(cloud_scope,'configuration',lambda t:{'documents':{}})
    monkeypatch.setattr(cloud_scope,'settings',lambda t:SimpleNamespace(api_key=''))
    with pytest.raises(ModelError):cloud_scope.validate_payload('synthetic',['synthetic-bridge-token-value'])

def test_bridge_capability_does_not_survive_failure(tmp_path):
    with pytest.raises(PortalError):PortalClient(tmp_path,api_port=18126).call('status')
    assert bridge_request.get() is None
    with pytest.raises(PortalError):PortalClient(tmp_path).call('../chat/completions')
    assert bridge_request.get() is None


def test_denied_bridge_has_portal_error_and_cleans_capability(tmp_path,monkeypatch):
    import httpx
    (tmp_path/'collector.token').write_text('synthetic-only-token',encoding='ascii')
    class Client:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,*args,**kwargs):raise ModelError('space_egress_denied')
    monkeypatch.setattr(httpx,'Client',lambda **kwargs:Client())
    with pytest.raises(PortalError) as e:PortalClient(tmp_path).call('status')
    assert e.value.code=='destination_scope_denied' and bridge_request.get() is None

def test_external_collector_startup_keeps_specific_portal_failure(tmp_path,monkeypatch):
    from ingestion.p33_service import PersonalService
    from persistence import portal_store
    from ingestion import processing_service
    monkeypatch.setattr(portal_store,'init_schema',lambda *a:None)
    class Manager:
        def __init__(self,*a):pass
        def ready(self):raise ValueError('processing_upgrade_required')
    monkeypatch.setattr(processing_service,'ProcessingManager',Manager)
    class Client:
        def call(self,*a,**k):raise PortalError('login_required')
    service=PersonalService.__new__(PersonalService);service.target=tmp_path/'synthetic'
    service.recover_runs=lambda:None;service.normal_sync_state=lambda:{};service.ensure_index=lambda:{};service.client=Client()
    service.startup(manage_collector=False,automatic_sync=False)
    assert service.collector_startup_error=='login_required'


def test_portal_bridge_permission_does_not_open_other_http_routes(tmp_path):
    import os,subprocess,sys
    from pathlib import Path
    code='''
from pathlib import Path
import httpx,socket,sys
from integrations.llm_client import ModelError
from security.personal_network import install
from security.portal_runtime import bridge_request
httpx.HTTPTransport.handle_request=lambda self,r:httpx.Response(200,request=r)
install(Path(sys.argv[1]),database_port=55592,collector_port=18126,cloud_endpoint='https://dashscope.aliyuncs.com/compatible-mode/v1',portal_enabled=True)
def denied(fn):
    try:fn()
    except ModelError:return
    raise AssertionError('unapproved endpoint allowed')
with httpx.Client(trust_env=False) as c:
    denied(lambda:c.post('http://127.0.0.1:18126/v1/status'))
    t=bridge_request.set('http://127.0.0.1:18126/v1/status')
    try:
        assert c.post('http://127.0.0.1:18126/v1/status').status_code==200
        denied(lambda:c.post('http://127.0.0.1:18126/v1/capture'))
        denied(lambda:c.get('http://127.0.0.1:18126/v1/status'))
        denied(lambda:c.post('https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions'))
        denied(lambda:c.post('http://127.0.0.1:11435/api/chat'))
        denied(lambda:socket.socket().connect(('1.1.1.1',443)))
    finally:bridge_request.reset(t)
'''
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
    p=subprocess.run([sys.executable,'-c',code,str(tmp_path/'network.jsonl')],env=env,capture_output=True,timeout=25)
    assert p.returncode==0,p.stderr.decode(errors='replace')
