"""Own and supervise the P3.3-only Playwright collector process."""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import socket
import time
from datetime import datetime, timezone

from integrations.portal_client import PortalClient, PortalError
from core.process_identity import is_owned_process, wait_for_exit, terminate_owned_process


class CollectorRuntime:
    def __init__(self, home: Path):
        self.home = Path(home).resolve()
        from core.paths import required_path
        from core.paths import collector_ports
        self.portal_dir = required_path('BJUT_COLLECTOR_ROOT')
        self.api_port,self.proxy_port=collector_ports()
        self.private = self.home / 'private'
        self.runs = self.home / 'runs'
        self.identity = self.private / 'collector-process.json'
        self.token_file = self.private / 'collector.token'
        self.node = shutil.which('node')
        self.process: subprocess.Popen | None = None
        self.owns_process = False
        self.client = PortalClient(self.private,api_port=self.api_port)

    def _secure_private(self):
        self.private.mkdir(parents=True, exist_ok=True)
        token = self.token_file
        if not token.exists():
            token.write_text(secrets.token_urlsafe(48), encoding='ascii')
        if os.name == 'nt':
            user = os.environ.get('USERNAME')
            if user:
                subprocess.run(['icacls', str(self.private), '/inheritance:r', '/grant:r',
                                f'{user}:(OI)(CI)F', 'SYSTEM:(OI)(CI)F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    def _expected(self):
        script = self.portal_dir / 'src/collector.mjs'
        return {'node': self.node or '', 'script': str(script.resolve()), 'private': str(self.private),
                'script_sha256': hashlib.sha256(script.read_bytes()).hexdigest()}

    def start(self):
        self._secure_private()
        if not self.node or not (self.portal_dir / 'node_modules' / 'playwright').exists():
            raise RuntimeError('collector_dependency_missing')
        expected = self._expected()
        if self.identity.exists():
            try:
                old = json.loads(self.identity.read_text('utf-8'))
                if old.get('node') == expected['node'] and old.get('script') == expected['script'] and self._pid_matches(old):
                    self.owns_process = True
                    if old.get('script_sha256') == expected['script_sha256']:
                        self.client.call('status', timeout=5)
                        return self.client
                    try:
                        self.client.call('shutdown', timeout=3)
                    except PortalError:
                        pass
                    exited = wait_for_exit(int(old['pid']), float(old['created_at']), expected['node'], expected['script'], 5)
                    if not exited:
                        exited = terminate_owned_process(int(old['pid']), float(old['created_at']), expected['node'], expected['script'])
                    if not exited:
                        raise RuntimeError('collector_update_stop_failed')
                    self.identity.unlink(missing_ok=True)
                    self.owns_process = False
            except (OSError, ValueError, PortalError):
                pass
        # A bound listener with no verifiable P3.3 identity is never adopted or stopped.
        try:
            self.client.call('status', timeout=2)
            raise RuntimeError('collector_not_owned')
        except PortalError:
            if self._listener_open(self.api_port):
                raise RuntimeError('collector_not_owned') from None
        for port in (self.proxy_port, self.api_port):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                try:
                    probe.bind(('127.0.0.1', port))
                except OSError:
                    raise RuntimeError('collector_port_unavailable') from None
        env = {key: os.environ[key] for key in
               ('PATH', 'SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'LOCALAPPDATA', 'APPDATA',
                'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH')
               if os.environ.get(key)}
        env.update({'P33_PRIVATE_DIR': str(self.private), 'P33_COLLECTOR_TOKEN': self.token_file.read_text('ascii').strip(),
                    'P33_COLLECTOR_PORT': str(self.api_port), 'P33_PROXY_PORT': str(self.proxy_port)})
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        self.process = subprocess.Popen([self.node, str(self.portal_dir / 'src/collector.mjs')],
                                        cwd=str(self.portal_dir), env=env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        creationflags=flags, close_fds=True)
        self.owns_process = True
        created = time.time()
        value = expected | {'pid': self.process.pid, 'created_at': created,
                            'recorded_at': datetime.now(timezone.utc).isoformat()}
        self.identity.write_text(json.dumps(value, separators=(',', ':')), encoding='utf-8')
        for _ in range(50):
            if self.process.poll() is not None:
                raise RuntimeError('collector_start_failed')
            try:
                self.client.call('status', timeout=2)
                return self.client
            except PortalError:
                time.sleep(.2)
        raise RuntimeError('collector_start_timeout')

    @staticmethod
    def _listener_open(port):
        from security.portal_runtime import bridge_request
        grant=bridge_request.set(f'http://127.0.0.1:{port}/v1/status')
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=.2):
                return True
        except OSError:
            return False
        finally:
            bridge_request.reset(grant)

    def _pid_matches(self, identity: dict) -> bool:
        try:
            expected=self._expected()
            if (Path(identity['script']).resolve()!=Path(expected['script']).resolve()
                    or Path(identity['node']).resolve()!=Path(expected['node']).resolve()):
                return False
            return is_owned_process(int(identity['pid']), float(identity['created_at']),
                                    identity['node'], identity['script'])
        except Exception:
            return False

    def stop(self):
        if not self.owns_process or not self.identity.exists():
            return False
        try:
            identity = json.loads(self.identity.read_text('utf-8'))
            if not self._pid_matches(identity):
                return False
            pid = int(identity['pid'])
            try:
                self.client.call('shutdown', timeout=3)
            except PortalError:
                pass
            if not wait_for_exit(pid, float(identity['created_at']), identity['node'], identity['script'], 5):
                if not terminate_owned_process(pid, float(identity['created_at']), identity['node'], identity['script']):
                    return False
            if is_owned_process(pid, float(identity['created_at']), identity['node'], identity['script']):
                return False
            self.owns_process = False
            self.process = None
            self.identity.unlink(missing_ok=True)
            return True
        except Exception:
            return False

