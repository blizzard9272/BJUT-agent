"""PID reuse must not misidentify an unrelated process as an owned PG app."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'tools'))
import p1_demo

def test_database_shutdown_checks_creation_identity_and_ignores_console_hosts(monkeypatch):
    expected={'ProcessId':123,'CreatedTicks':'1000','CommandLine':'python tools/p1_serve.py config.json'}
    state={'processes':[expected,{'ProcessId':124,'CreatedTicks':'1000','CommandLine':'conhost.exe 0x4'}]}
    monkeypatch.setattr(p1_demo,'powershell',lambda code:[dict(expected,CreatedTicks='2000')])
    assert not p1_demo.owned_application_alive(state)
    monkeypatch.setattr(p1_demo,'powershell',lambda code:[expected])
    assert p1_demo.owned_application_alive(state)
    monkeypatch.setattr(p1_demo,'powershell',lambda code:[])
    assert not p1_demo.owned_application_alive(state)
