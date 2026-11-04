"""Owned, loopback-only, CPU Qwen reranker lifecycle; no model downloads."""
from pathlib import Path
import ipaddress
import json
import subprocess
import time
import httpx

from core.paths import runtime_root
UNIT = 'bjut-p33-reranker'
PORT = 18107


def wsl(*args):
    result = subprocess.run(['wsl.exe', '-d', 'Ubuntu', '-u', 'root', '--exec', *args],
                            capture_output=True, timeout=45)
    if result.returncode:
        raise RuntimeError('local_reranker_lifecycle_failed')
    return result.stdout.decode('utf-8', 'replace')


def linux(path):
    value = Path(path).resolve()
    if not value.drive:
        raise RuntimeError('windows_drive_required_for_wsl')
    return '/mnt/' + value.drive[0].lower() + '/' + str(value.relative_to(value.anchor)).replace('\\', '/')


def verified(binary, model):
    properties = wsl('systemctl', 'show', UNIT, '-p', 'MainPID', '-p', 'ExecStart',
                     '-p', 'IPAddressAllow', '-p', 'IPAddressDeny', '-p', 'ActiveState')
    values = dict(line.split('=', 1) for line in properties.splitlines() if '=' in line)
    return (values.get('ActiveState') == 'active' and int(values.get('MainPID', 0)) > 0
            and linux(binary) in values.get('ExecStart', '') and linux(model) in values.get('ExecStart', '')
            and {ipaddress.ip_network(x, strict=False) for x in values.get('IPAddressAllow', '').split()} ==
                {ipaddress.ip_network('127.0.0.1/32'), ipaddress.ip_network('::1/128')}
            and {ipaddress.ip_network(x, strict=False) for x in values.get('IPAddressDeny', '').split()} ==
                {ipaddress.ip_network('0.0.0.0/0'), ipaddress.ip_network('::/0')})


def ensure():
    receipt = json.loads((runtime_root() / 'models/retrieval/runtime-receipt.json').read_text('utf-8'))
    binary = runtime_root() / 'runtime/reranker-bin' / ('llama-' + receipt['release']) / 'llama-server'
    model = runtime_root() / 'models/retrieval/qwen3-reranker-0.6b-q8_0.gguf'
    if not binary.is_file() or not model.is_file():
        raise RuntimeError('local_reranker_files_missing')
    state = wsl('systemctl', 'show', UNIT, '-p', 'ActiveState', '--value').strip()
    if state != 'active':
        if wsl('systemctl', 'show', UNIT, '-p', 'LoadState', '--value').strip() == 'loaded':
            wsl('systemctl', 'reset-failed', UNIT)
        wsl('systemd-run', '--unit=' + UNIT, '--property=IPAddressDeny=any',
            '--property=IPAddressAllow=127.0.0.1/32 ::1/128', '--property=IPAccounting=yes',
            '--property=WorkingDirectory=' + linux(binary.parent),
            linux(binary), '-m', linux(model), '--host', '127.0.0.1', '--port', str(PORT),
            '--reranking', '--pooling', 'rank', '--parallel', '1', '--ctx-size', '2048',
            '--batch-size', '2048', '--ubatch-size', '2048', '-t', '4', '-ngl', '0', '--no-webui')
    if not verified(binary, model):
        raise RuntimeError('local_reranker_policy_unverified')
    for _ in range(60):
        try:
            with httpx.Client(trust_env=False, timeout=2) as client:
                if client.get(f'http://127.0.0.1:{PORT}/health').status_code == 200:
                    return {'ready': True, 'unit': UNIT, 'port': PORT, 'device': 'cpu', 'release': receipt['release']}
        except httpx.HTTPError:
            pass
        time.sleep(.5)
    raise RuntimeError('local_reranker_start_timeout')


def stop():
    receipt_path = runtime_root() / 'models/retrieval/runtime-receipt.json'
    if not receipt_path.is_file():
        return
    receipt = json.loads(receipt_path.read_text('utf-8'))
    binary = runtime_root() / 'runtime/reranker-bin' / ('llama-' + receipt['release']) / 'llama-server'
    model = runtime_root() / 'models/retrieval/qwen3-reranker-0.6b-q8_0.gguf'
    if wsl('systemctl', 'show', UNIT, '-p', 'ActiveState', '--value').strip() == 'active':
        if not verified(binary, model):
            raise RuntimeError('local_reranker_identity_changed')
        wsl('systemctl', 'stop', UNIT)


if __name__ == '__main__':
    try:
        print(json.dumps(ensure()))
    except Exception as error:
        print(json.dumps({'error_code': str(error) if str(error).isascii() else type(error).__name__}))
        raise SystemExit(1)
