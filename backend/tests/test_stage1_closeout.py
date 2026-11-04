"""Synthetic ownership gates; no real service lifecycle operations."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import pytest

ROOT = Path(__file__).resolve().parents[2]

@pytest.fixture
def services(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location('isolated_local_services', ROOT/'scripts/ops/local_services.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    return module

def test_configuration_rejects_legacy_cluster(services, tmp_path):
    config = tmp_path/'var/config/services.json'
    config.parent.mkdir(parents=True)
    data = {'schema': 1, 'database': {k: str(tmp_path/'var'/k) for k in ['cluster','bin','identity','admin_file']}}
    config.write_text(json.dumps(data))
    assert services.load(config) == data
    data['database']['cluster'] = str(tmp_path/'work/P1_PostgreSQL/cluster')
    config.write_text(json.dumps(data))
    with pytest.raises(RuntimeError, match='database_path_outside_var'):
        services.load(config)

@pytest.mark.parametrize('kind', ['database','model'])
def test_unknown_listener_is_not_adopted(services, monkeypatch, tmp_path, kind):
    monkeypatch.setattr(services, 'listening', lambda port: True)
    config = {'port':55433 if kind=='database' else 11435, 'identity':str(tmp_path/'absent.json'),
              'bin':str(tmp_path), 'cluster':str(tmp_path/'cluster'), 'executable':str(tmp_path/'ollama.exe')}
    if kind=='database':
        credentials=tmp_path/'synthetic-admin.url'
        credentials.write_text('postgresql://synthetic@127.0.0.1:55433/postgres')
        config['admin_file']=str(credentials)
    with pytest.raises(RuntimeError, match='listener_not_owned'):
        getattr(services, kind)({kind:config})

def test_reused_identity_is_rejected(services, monkeypatch, tmp_path):
    monkeypatch.setattr(services, 'process', lambda pid: {'pid':pid,'created_at':200,
        'executable':str(tmp_path/'ollama.exe'),'command_line':'ollama.exe serve'})
    assert not services.owned({'pid':123,'created_at':100}, tmp_path/'ollama.exe', 'serve')

def test_app_stop_keeps_shared_model_running(monkeypatch, tmp_path):
    from core.paths import Paths
    monkeypatch.setattr(Paths, 'load', lambda: SimpleNamespace(state=tmp_path,
        runtime_file=tmp_path/'runtime.json',source=ROOT/'backend/src',version_file=ROOT/'VERSION'))
    spec = importlib.util.spec_from_file_location('app_stop_boundary', ROOT/'backend/src/core/launcher.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.IDENTITY.parent.mkdir()
    module.IDENTITY.write_text('{"pid":123,"process_created_at":100}')
    monkeypatch.setattr(module, 'read_runtime', lambda: {'port':55574})
    monkeypatch.setattr(module, 'owned', lambda value: True)
    monkeypatch.setattr(module, 'wait_for_exit', lambda *args: True)
    from integrations import reranker_runtime
    monkeypatch.setattr(reranker_runtime, 'stop', lambda: pytest.fail('Shared lifecycle forbidden'))
    assert module.stop() == 0
    assert not module.IDENTITY.exists()

def test_pg_identity_accepts_slashes_but_rejects_prefix(services, monkeypatch, tmp_path):
    exe=tmp_path/'postgres.exe';cluster=tmp_path/'cluster'
    data={'created_at':100,'executable':str(exe),'command_line':f'"{exe.as_posix()}" -D "{cluster.as_posix()}"'}
    monkeypatch.setattr(services,'process',lambda pid:data)
    assert services.owned({'pid':1,'created_at':100},exe,str(cluster))
    data['command_line']=f'"{exe.as_posix()}" -D "{cluster.as_posix()}-other"'
    assert not services.owned({'pid':1,'created_at':100},exe,str(cluster))

def test_frozen_copy_preserves_source_and_refuses_reuse(tmp_path):
    spec=importlib.util.spec_from_file_location('frozen_copy',ROOT/'scripts/ops/stage1_closeout.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    source=tmp_path/'source';source.mkdir();(source/'sample').write_text('SYNTHETIC')
    destination=tmp_path/'destination';before=module.inventory(source)
    assert module.frozen_copy(source,destination)==before
    assert module.inventory(source)==before
    with pytest.raises(RuntimeError,match='occupied'):module.frozen_copy(source,destination)
    with pytest.raises(RuntimeError,match='overlap'):module.frozen_copy(source,source/'nested')

@pytest.mark.parametrize('model_name',['DocumentSummary','SearchHit'])
@pytest.mark.parametrize('timestamp',['2026-10-30 17:45:12.090197+08','2026-10-30T17:45:12.090197+08:00'])
def test_existing_postgres_timestamp_serializes_without_changing_input(model_name,timestamp):
    from api import application
    source={'id':1,'title':'SYNTHETIC','source_kind':'web','url':'https://example.invalid/synthetic',
            'published_at':None,'collected_at':timestamp,'content_fingerprint':'f'*64,'enabled':True,
            'chunk_id':1,'document_id':1,'admission_year':None,'locator':'SYNTHETIC',
            'excerpt':'SYNTHETIC','score':1.0,'context':'SYNTHETIC'}
    model=getattr(application,model_name).model_validate(source)
    assert model.collected_at.utcoffset().total_seconds()==8*3600
    assert model.model_dump(mode='json')['collected_at'].endswith('+08:00')
    assert source['collected_at']==timestamp

def test_invalid_timestamp_still_rejected():
    from pydantic import TypeAdapter,ValidationError
    from api.application import ResponseDateTime
    with pytest.raises(ValidationError):TypeAdapter(ResponseDateTime).validate_python('invalid timestamp+08')

def test_wrong_cluster_identifier_is_rejected_before_start(services,monkeypatch,tmp_path):
    cluster=tmp_path/'cluster';cluster.mkdir();(cluster/'PG_VERSION').write_text('18')
    credentials=tmp_path/'admin.url';credentials.write_text('postgresql://synthetic@127.0.0.1:55433/postgres')
    calls=[]
    monkeypatch.setattr(services,'listening',lambda port:False)
    def inspect_only(command,**options):
        calls.append(command)
        assert command[0].endswith('pg_controldata.exe')
        return SimpleNamespace(returncode=0,stdout=b'Database system identifier: 222\n')
    monkeypatch.setattr(services.subprocess,'run',inspect_only)
    with pytest.raises(RuntimeError,match='mismatch_before_start'):
        services.database({'database':{'cluster':str(cluster),'bin':str(tmp_path),'port':55433,
            'identity':str(tmp_path/'identity.json'),'admin_file':str(credentials),'system_identifier':'111'}})
    assert len(calls)==1
