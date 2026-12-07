"""Start and stop only the P3.3 process whose identity is recorded locally."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.request import Request, build_opener, ProxyHandler
from core.process_identity import inspect_process, is_owned_process, wait_for_exit, terminate_owned_process

from core.paths import Paths
from core.version import product_version
paths = Paths.load()
VERSION=product_version(paths.version_file)
HOME = paths.state
RUNTIME = paths.runtime_file
IDENTITY = HOME / 'runtime' / 'server-process.json'
SERVER = paths.source / 'main.py'
PYTHON = Path(sys.executable).resolve()


def read_runtime():
    value = json.loads(RUNTIME.read_text('utf-8'))
    if (Path(value['home']).resolve() != HOME or value.get('data_domain') != 'internal_personal'
            or not str(value.get('rag_budget_run_id') or '').startswith('P33-')):
        raise RuntimeError('personal_runtime_mismatch')
    return value


def identity_for(pid: int, created: float) -> dict:
    proc = inspect_process(pid)
    if not proc:
        raise RuntimeError('process_identity_unavailable')
    return {'pid': pid, 'created_at': created, 'python': str(PYTHON.resolve()),
            'script': str(SERVER.resolve()), 'recorded_at': time.time(),
            'process_created_at': proc['created_at']}


def owned(value: dict) -> bool:
    try:
        return is_owned_process(int(value['pid']), float(value['process_created_at']), PYTHON, SERVER)
    except Exception:
        return False


def listener(port: int) -> bool:
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=.2):
            return True
    except OSError:
        return False


def health(port: int) -> dict | None:
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(f'http://127.0.0.1:{port}/api/runtime', timeout=2) as response:
            value = json.loads(response.read(32768).decode('utf-8'))
        if value.get('release') != VERSION or value.get('data_space', {}).get('data_domain') != 'internal_personal':
            return None
        return {'available': True, 'release': VERSION, 'personal_domain': True,
                'external_allowed': value.get('external_allowed'),
                'local_model_only': value.get('local_model_only') is True}
    except Exception:
        return None


def clean_environment() -> dict:
    names = ('PATH', 'SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'LOCALAPPDATA', 'APPDATA', 'USERNAME',
             'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH')
    env = {name: os.environ[name] for name in names if os.environ.get(name)}
    env.update({'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8'})
    temporary = HOME / 'runtime' / 'tmp'
    temporary.mkdir(parents=True, exist_ok=True)
    env.update(TEMP=str(temporary), TMP=str(temporary))
    for name in ('BJUT_SOURCE_ROOT','BJUT_RUNTIME_ROOT','BJUT_RUNTIME_FILE','BJUT_FRONTEND_DIST','BJUT_COLLECTOR_ROOT','BJUT_PARSER_ROOT','BJUT_PARSER_SOURCE_ROOT','BJUT_VERSION_FILE'):
        env[name] = os.environ[name]
    for name in ('BJUT_COLLECTOR_PORT','BJUT_PROXY_PORT','BJUT_DOC_WSL_DISTRIBUTION',
                 'BJUT_CLOUD_POLICY_FILE','BJUT_WEB_POLICY_FILE','BJUT_ENV_FILE','BJUT_PROVIDER_CALLS_ALLOWED','BJUT_EXPERIMENTAL_CLOUD_DAILY'):
        if os.environ.get(name):env[name]=os.environ[name]
    if os.environ.get('BJUT_CLOUD_POLICY_FILE'):
        cloud = json.loads(Path(os.environ['BJUT_CLOUD_POLICY_FILE']).read_text('utf-8'))
        if cloud.get('credential_source') == 'process_environment' and os.environ.get('DASHSCOPE_API_KEY'):
            env['DASHSCOPE_API_KEY'] = os.environ['DASHSCOPE_API_KEY']
    return env


def write_identity(value: dict):
    IDENTITY.parent.mkdir(parents=True, exist_ok=True)
    temporary = IDENTITY.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, separators=(',', ':')), encoding='utf-8')
    temporary.replace(IDENTITY)


def start():
    runtime = read_runtime(); port = int(runtime['port'])
    if not PYTHON.is_file() or not SERVER.is_file():
        raise RuntimeError('runtime_dependency_missing')
    if IDENTITY.is_file():
        try:
            old = json.loads(IDENTITY.read_text('utf-8'))
            if owned(old):
                result = health(port)
                if result:
                    print(json.dumps(result | {'already_running': True}, ensure_ascii=False)); return 0
                raise RuntimeError('owned_process_unhealthy')
        except (OSError, ValueError, KeyError):
            pass
    if listener(port):
        raise RuntimeError('port_in_use_not_owned')
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try: probe.bind(('127.0.0.1', port))
        except OSError: raise RuntimeError('port_in_use_not_owned') from None
    from security.cloud_scope import configuration, settings
    cloud_mode = runtime.get('generation_mode', 'local') == 'cloud'
    cloud = configuration(Path(runtime['target']))
    if bool(cloud) != cloud_mode:
        raise RuntimeError('generation_mode_policy_mismatch')
    if cloud_mode:
        settings(Path(runtime['target']))  # No paid probe, no local generation dependency.
    else:
        local_preflight(runtime)
    return spawn(runtime, port)


def local_preflight(runtime):
    from integrations.local_model import verify_model, ENDPOINT, MODEL
    from persistence.postgres_store import engine_for
    target = Path(runtime['target'])
    with engine_for(str(target.resolve())).connect() as connection:
        row = connection.exec_driver_sql('SELECT * FROM p32_model_route WHERE singleton=1').mappings().first()
    model_route = dict(row) if row else None
    if (not model_route or model_route.get('endpoint') != ENDPOINT or model_route.get('model') != MODEL
            or not model_route.get('verified_tools') or model_route.get('context_tokens') != 8192
            or model_route.get('max_output_tokens') != 900):
        raise RuntimeError('local_model_route_missing')
    # P3.3 owns only its application and collector. Verify the existing local
    # Ollama endpoint, but never start or reconfigure the shared P3.2 model unit.
    verify_model(model_route)
    from integrations.local_retrieval import verify_embedding_model
    verify_embedding_model()
    # Hybrid QA uses the existing Ollama embedding model, with no CPU reranker.


def spawn(runtime, port):
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    IDENTITY.parent.mkdir(parents=True, exist_ok=True)
    with (IDENTITY.parent / 'server.log').open('ab') as log:
        process = subprocess.Popen([str(PYTHON), '-u', str(SERVER)], cwd=str(HOME), env=clean_environment(),
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                   creationflags=flags, close_fds=True)
    created = time.time()
    write_identity(identity_for(process.pid, created))
    for _ in range(90):
        if process.poll() is not None:
            IDENTITY.unlink(missing_ok=True)
            raise RuntimeError('server_start_failed')
        result = health(port)
        if result:
            print(json.dumps(result | {'started': True}, ensure_ascii=False)); return 0
        time.sleep(.5)
    if owned(json.loads(IDENTITY.read_text('utf-8'))):
        process.terminate()
    raise RuntimeError('server_start_timeout')


def stop():
    runtime = read_runtime(); port = int(runtime['port'])
    if not IDENTITY.is_file():
        if listener(port):
            raise RuntimeError('port_in_use_not_owned')
        print(json.dumps({'stopped': False, 'owned_process': False})); return 0
    value = json.loads(IDENTITY.read_text('utf-8'))
    if not owned(value):
        raise RuntimeError('process_not_owned')
    token_file = HOME / 'private' / 'collector.token'
    try:
        token = token_file.read_text('ascii').strip()
        request = Request(f'http://127.0.0.1:{port}/api/p33/control/shutdown', method='POST',
                          headers={'X-P33-Control-Token': token})
        with build_opener(ProxyHandler({})).open(request, timeout=3): pass
    except Exception:
        pass
    if not wait_for_exit(int(value['pid']), float(value['process_created_at']), PYTHON, SERVER, 20):
        if not owned(value): raise RuntimeError('process_identity_changed')
        if not terminate_owned_process(int(value['pid']), float(value['process_created_at']), PYTHON, SERVER):
            raise RuntimeError('server_stop_timeout') from None
    IDENTITY.unlink(missing_ok=True)
    # Application ownership never grants lifecycle rights over shared model units.
    print(json.dumps({'stopped': True, 'owned_process': True})); return 0


def status():
    runtime = read_runtime(); port = int(runtime['port'])
    if not IDENTITY.is_file():
        print(json.dumps({'available': bool(health(port)), 'owned_process': False})); return 0
    value = json.loads(IDENTITY.read_text('utf-8'))
    result = health(port)
    print(json.dumps((result or {'available': False}) | {'owned_process': owned(value)}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    try:
        action = sys.argv[1] if len(sys.argv) > 1 else 'status'
        if action not in {'start', 'stop', 'status'}: raise RuntimeError('action_invalid')
        raise SystemExit({'start': start, 'stop': stop, 'status': status}[action]())
    except Exception as error:
        code = getattr(error, 'code', None) or (str(error) if str(error) and str(error).isascii() else 'launcher_error')
        print(json.dumps({'error_code': code}))
        raise SystemExit(1)
