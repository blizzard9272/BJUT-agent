from __future__ import annotations

import json
from pathlib import Path
import sys

HOME = Path(__file__).resolve().parents[1]
ROOT = HOME.parents[2]
sys.path.insert(0, str(HOME / 'app'))

import collector_runtime


class FakeClient:
    def __init__(self):
        self.calls = []

    def call(self, action, **kwargs):
        self.calls.append(action)
        return {'stopped': True}


def _runtime(tmp_path):
    runtime = collector_runtime.CollectorRuntime(tmp_path)
    runtime.private.mkdir(parents=True)
    runtime.identity.write_text(json.dumps({
        'pid': 4242, 'created_at': 100.0, 'node': 'C:/node.exe',
        'script': str(runtime.portal_dir / 'collector.mjs'),
    }), encoding='utf-8')
    runtime.client = FakeClient()
    runtime.owns_process = True
    return runtime


def test_stop_clears_ownership_only_after_confirmed_owned_process_exit(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    monkeypatch.setattr(runtime, '_pid_matches', lambda value: True)
    monkeypatch.setattr(collector_runtime, 'wait_for_exit', lambda *args: True)
    monkeypatch.setattr(collector_runtime, 'is_owned_process', lambda *args: False)

    assert runtime.stop() is True
    assert runtime.owns_process is False
    assert runtime.process is None
    assert runtime.client.calls == ['shutdown']
    assert not runtime.identity.exists()


def test_stop_keeps_identity_and_ownership_when_owned_process_does_not_exit(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    monkeypatch.setattr(runtime, '_pid_matches', lambda value: True)
    monkeypatch.setattr(collector_runtime, 'wait_for_exit', lambda *args: False)
    monkeypatch.setattr(collector_runtime, 'terminate_owned_process', lambda *args: False)

    assert runtime.stop() is False
    assert runtime.owns_process is True
    assert runtime.identity.exists()
