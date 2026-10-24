"""Windows local demo lifecycle. No formal migrations or provider requests."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from uuid import uuid4

from demo_data import digest, initialize_demo, reset_demo, write_json

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / 'work/M6.1'
PYTHON = ROOT / 'backend/.venv/Scripts/python.exe'
sys.path.insert(0, str(ROOT / 'backend'))
from version import APP_VERSION


def powershell(script):
    result = subprocess.run(['powershell.exe', '-NoProfile', '-Command', script],
                            capture_output=True, encoding='utf-8', errors='replace',
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError('Process identity inspection failed')
    return json.loads(result.stdout.lstrip('\ufeff') or '[]')


def process_tree(root_pid):
    script = """
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    function OwnedTree([int]$processId) {
        $p = Get-CimInstance Win32_Process -Filter "ProcessId = $processId"
        if ($null -eq $p) { return }
        foreach ($child in @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $processId")) {
            OwnedTree $child.ProcessId
        }
        [pscustomobject]@{ ProcessId=$p.ProcessId; CreatedTicks=$p.CreationDate.ToUniversalTime().Ticks.ToString(); CommandLine=$p.CommandLine; ExecutablePath=$p.ExecutablePath }
    }
    ConvertTo-Json -Depth 5 -InputObject @(OwnedTree ROOT_PID)
    """.replace('ROOT_PID', str(int(root_pid)))
    return powershell(script)


def alive(identities):
    if not identities:
        return False
    pids = ','.join(str(int(x['ProcessId'])) for x in identities)
    return bool(powershell("[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); "
        + f"ConvertTo-Json -InputObject @(Get-Process -Id {pids} -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)"))


def stop_owned(state, check_only=False):
    args = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
            str(ROOT / 'tools/Stop-Owned.ps1'), '-IdentityFile', str(state)]
    if check_only:
        args.append('-CheckOnly')
    result = subprocess.run(args, capture_output=True, text=True, encoding='utf-8', errors='replace',
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError('Owned identity stop refused; inspect ' + str(state))


@contextmanager
def exclusive(path):
    import msvcrt
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError('Demo data or launcher is in use; no reset/duplicate start allowed') from None
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def tree_hash(directory):
    return sha256(''.join(p.relative_to(directory).as_posix() + ':' + digest(p) + '\n'
                  for p in sorted(directory.rglob('*')) if p.is_file()).encode()).hexdigest()


def source_hash():
    paths = list((ROOT / 'backend').glob('*.py')) + list((ROOT / 'frontend/src').rglob('*'))
    paths += list((ROOT / 'backend/migrations').rglob('*.py'))
    paths += [ROOT / 'backend' / name for name in ('requirements.txt','requirements.lock.txt')]
    paths += list((ROOT / 'frontend/public').rglob('*')) + list((ROOT / 'tools').glob('*'))
    paths += [ROOT / 'frontend' / p for p in ('index.html', 'package.json', 'package-lock.json', 'vite.config.js')]
    return sha256(''.join(p.relative_to(ROOT).as_posix() + ':' + digest(p) + '\n'
                  for p in sorted(paths) if p.is_file()).encode()).hexdigest()


def verify_runtime(state):
    import httpx
    with httpx.Client(trust_env=False, timeout=3) as c:
        info = c.get(state['url'] + '/api/runtime').raise_for_status().json()
        api = c.get(state['url'] + '/openapi.json').raise_for_status().json()
    expected = state['runtime']
    if info != {'version': APP_VERSION, **expected} or api['info']['version'] != APP_VERSION:
        raise RuntimeError('Port does not serve the expected demo instance/version')
    if expected['source_sha256'] != source_hash():
        raise RuntimeError('Application changed; stop the owned instance then start to rebuild')
    if expected['build_sha256'] != tree_hash(Path(state['frontend_dist'])):
        raise RuntimeError('Running frontend build integrity mismatch')


def start(home, port):
    import httpx
    import shutil
    state_path = home / 'services.json'
    if state_path.exists():
        saved = json.loads(state_path.read_text('utf-8'))
        if alive(saved['processes']):
            stop_owned(state_path, True)
            if port != saved['port']:
                raise RuntimeError('This demo is already running on its recorded port; stop it before selecting another')
            verify_runtime(saved)
            print(saved['url'], flush=True)
            return
    if port in (8001, 5173) or not 1024 <= port <= 65535:
        raise ValueError('Use a separate demo port (default 8088); 8001/5173 are reserved')
    # Exclusive bind is a preflight only; readiness also checks our exact instance.
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(('127.0.0.1', port))
        except OSError:
            raise RuntimeError(f'Port {port} is occupied; existing service retained. Choose -Port <free-port>.') from None
    run = home / 'runs' / uuid4().hex
    run.mkdir(parents=True)
    clean = dict(os.environ)
    clean.update(PYTHONIOENCODING='utf-8', BJUT_PROVIDER_CALLS_ALLOWED='false', BJUT_EMBEDDING_ENABLED='false',
                 DASHSCOPE_API_KEY='', BJUT_EMBEDDING_API_KEY='')
    # Existing dependencies only; npm run build never installs packages or contacts a registry.
    with (run / 'build.log').open('w', encoding='utf-8') as log:
        built = subprocess.run(['cmd.exe', '/d', '/c', 'npm', 'run', 'build'], cwd=ROOT / 'frontend',
                               env=clean, stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
    if built.returncode:
        raise RuntimeError('Frontend build failed: ' + str(run / 'build.log'))
    shutil.copytree(ROOT / 'frontend/dist', run / 'dist')
    db = initialize_demo(home, ROOT / 'backend/data/bjut.sqlite3')
    runtime = {'mode': 'demo', 'instance_id': run.name, 'source_sha256': source_hash(),
               'build_sha256': tree_hash(run / 'dist'), 'provider_calls_allowed': False}
    config = {'database': str(db), 'frontend_dist': str(run / 'dist'), 'port': port,
              'runtime': runtime, 'audit': str(run / 'migration-audit.json')}
    config_path = run / 'config.json'
    write_json(config_path, config)
    with (run / 'server.log').open('w', encoding='utf-8') as log:
        process = subprocess.Popen([str(PYTHON), str(ROOT / 'tools/serve_demo.py'), str(config_path)],
            cwd=ROOT / 'backend', env=clean, stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
    state = {'url': f'http://127.0.0.1:{port}', 'port': port, 'runtime': runtime,
             'database': str(db), 'frontend_dist': str(run / 'dist'), 'run': str(run), 'processes': []}
    try:
        state['processes'] = process_tree(process.pid)
        if not state['processes']:
            raise RuntimeError('Demo exited before identity capture')
        write_json(state_path, state)
        for _ in range(150):
            if process.poll() is not None:
                raise RuntimeError('Demo startup failed: ' + str(run / 'server.log'))
            try:
                verify_runtime(state)
                break
            except httpx.HTTPError:
                time.sleep(.1)
        else:
            raise RuntimeError('Demo readiness timed out: ' + str(run / 'server.log'))
        # Capture the actual interpreter child too (Windows venv redirector).
        state['processes'] = process_tree(process.pid)
        write_json(state_path, state)
        stop_owned(state_path, True)
        print(state['url'], flush=True)
    except BaseException:
        # Refresh only descendants of our still-owned Popen process, never a port owner.
        if process.poll() is None:
            state['processes'] = process_tree(process.pid)
            write_json(state_path, state)
            stop_owned(state_path)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'stop', 'status', 'reset'])
    parser.add_argument('--port', type=int, default=8088)
    parser.add_argument('--home', type=Path, default=WORK / 'demo')
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args()
    if args.check_only and args.action not in ('stop', 'status'):
        raise ValueError('CheckOnly is supported for status/stop; no action performed')
    home = args.home.resolve()
    if not home.is_relative_to(WORK.resolve()) or home == WORK.resolve():
        raise ValueError('Demo home must be a child of work/M6.1; formal data is never a target')
    home.mkdir(parents=True, exist_ok=True)
    with exclusive(home / '.launcher.lock'):
        state_path = home / 'services.json'
        if args.action == 'start':
            start(home, args.port)
        elif args.action in ('stop', 'status'):
            if not state_path.exists():
                print('No owned demo instance recorded.')
                return
            state = json.loads(state_path.read_text('utf-8'))
            stop_owned(state_path, args.check_only or args.action == 'status')
            if args.action == 'status':
                if not alive(state['processes']):
                    print('Demo stopped; persistent data retained.')
                else:
                    verify_runtime(state)
                    print(state['url'])
            else:
                print('Identity check passed.' if args.check_only else 'Demo stopped; persistent data retained.')
        else:
            if state_path.exists() and alive(json.loads(state_path.read_text('utf-8'))['processes']):
                raise RuntimeError('Stop the owned demo before explicit reset')
            with exclusive(home / 'data/.in-use.lock'):
                # Release the Windows lock before renaming the directory, while the
                # launcher lock prevents a concurrent controlled start.
                pass
            archive = reset_demo(home)
            print('Demo reset from verified baseline. Previous data retained at ' + str(archive))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2)
