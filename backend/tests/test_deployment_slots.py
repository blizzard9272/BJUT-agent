"""Installed path binding must retain the synthetic-only egress boundary."""
import json
from pathlib import Path
from contextlib import contextmanager
import pytest
from integrations.llm_client import ModelError
from security import cloud_scope

ROOT=Path(__file__).resolve().parents[2]

@pytest.mark.parametrize('formal',[False,True])
def test_installed_scope_uses_explicit_project_root_and_still_denies_formal(monkeypatch,tmp_path,formal):
    target=ROOT/('var/state/personal/denied.pg.json' if formal else 'var/trials/unit-synthetic/data.pg.json')
    cfg={'version':2,'target':str(target),'data_class':'explicit_authorized','documents':{},'max_calls':20,
         'space_id':'synthetic','policy_revision':1,'nonce':'synthetic-nonce',
         'purposes':dict.fromkeys(['document','query','context','history'],True)}
    file=tmp_path/'policy.json';file.write_text(json.dumps(cfg))
    monkeypatch.setenv('BJUT_CLOUD_POLICY_FILE',str(file));monkeypatch.setenv('BJUT_EXPERIMENTAL_CLOUD_DAILY','synthetic_only')
    monkeypatch.setenv('BJUT_VERSION_FILE',str(ROOT/'VERSION'))
    monkeypatch.setattr(cloud_scope,'__file__',str(tmp_path/'installed/Lib/site-packages/security/cloud_scope.py'))
    from security import data_domains
    from persistence import postgres_store
    monkeypatch.setattr(data_domains,'policy',lambda p:{'space_id':'synthetic','external_allowed':False,'revision':1})
    class Connection:
        def exec_driver_sql(self,*a):return self
        def scalar_one(self):return 'synthetic-nonce'
    class Engine:
        @contextmanager
        def connect(self):yield Connection()
    monkeypatch.setattr(postgres_store,'engine_for',lambda p:Engine())
    if formal:
        with pytest.raises(ModelError) as e:cloud_scope.configuration(target)
        assert e.value.code=='cloud_scope_denied'
    else:assert cloud_scope.configuration(target)==cfg
