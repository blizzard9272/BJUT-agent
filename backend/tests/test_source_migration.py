"""Packaging and fail-closed configuration gates for the source relocation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import pytest
from core.paths import Paths


def test_missing_path_never_initializes_a_target(monkeypatch,tmp_path):
    for name in list(os.environ):
        if name.startswith('BJUT_'):monkeypatch.delenv(name)
    with pytest.raises(RuntimeError,match='missing_absolute_path:BJUT_SOURCE_ROOT'):Paths.load()
    assert not list(tmp_path.iterdir())


def test_relative_path_is_rejected(monkeypatch):
    monkeypatch.setenv('BJUT_SOURCE_ROOT','backend/src')
    with pytest.raises(RuntimeError,match='missing_absolute_path'):Paths.load()


def test_installed_packages_and_graph_bind_same_module_objects(tmp_path):
    script='''
import sys
from pathlib import Path
import main
from agent import personal_graph, rag_agent, rag_graph
from security import personal_network, model_network
before=rag_graph.Workflow.model
personal_graph.install()
assert rag_graph.Workflow.model is not before
assert personal_graph._originals['model'] is before
assert personal_network is not model_network
assert not any(name in sys.modules for name in ['rag_graph','rag_agent','personal_graph','local_network','storage'])
print(main.__file__)
'''
    result=subprocess.run([sys.executable,'-c',script],cwd=tmp_path,capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stderr
    assert 'backend' in result.stdout


def test_personal_guard_blocks_unapproved_destinations_before_send(tmp_path):
    script='''
import socket, sys, asyncio
from security.personal_network import install
from integrations.llm_client import ModelError
install(sys.argv[1],database_port=55543)
asyncio.run(asyncio.sleep(0))
for target in [('1.1.1.1',443),('127.0.0.1',55432),('127.0.0.1',11434)]:
    try: socket.create_connection(target,timeout=.1)
    except ModelError: pass
    else: raise AssertionError('unexpected send')
try: socket.getaddrinfo('example.invalid',443)
except ModelError: pass
else: raise AssertionError('unexpected DNS')
import httpx
try: httpx.get('https://example.invalid',trust_env=False)
except ModelError: pass
else: raise AssertionError('unexpected HTTP')
'''
    log=tmp_path/'guard.jsonl'
    result=subprocess.run([sys.executable,'-c',script,str(log)],cwd=tmp_path,capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stderr
    records=[json.loads(row) for row in log.read_text('utf-8').splitlines()]
    assert len([row for row in records if not row['allowed']])==5
