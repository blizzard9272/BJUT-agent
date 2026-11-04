"""Explicit public-weight download/import. Never imports or reads personal material."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import time
import tarfile
from pathlib import PurePosixPath
import httpx

from core.paths import runtime_root, required_path
HOME = runtime_root()
ROOT = required_path('BJUT_PROJECT_ROOT')
DEST = HOME / 'models' / 'retrieval.search'
STORE = ROOT / 'work/P3_Intranet/Ollama/models'


def download(client, url, destination, expected=None):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and (not expected or checksum(destination) == expected):
        return checksum(destination)
    part = destination.with_suffix(destination.suffix + '.part')
    offset = part.stat().st_size if part.exists() else 0
    with client.stream('GET', url, headers={'Range': f'bytes={offset}-'} if offset else {}) as response:
        response.raise_for_status()
        append = offset and response.status_code == 206
        with part.open('ab' if append else 'wb') as stream:
            for data in response.iter_bytes(1024 * 1024):
                stream.write(data)
    digest = checksum(part)
    if expected and digest != expected:
        raise RuntimeError('public_weight_checksum_mismatch')
    part.replace(destination)
    return digest


def checksum(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def install_reranker_runtime(client):
    receipt_file = DEST / 'runtime-receipt.json'
    if receipt_file.exists():
        receipt = json.loads(receipt_file.read_text('utf-8'))
        binary = HOME / 'runtime/reranker-bin' / ('llama-' + receipt['release']) / 'llama-server'
        if binary.is_file():
            return
    response = client.get('https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=5')
    response.raise_for_status()
    release = next(item for item in response.json() if any(
        asset['name'].endswith('bin-ubuntu-x64.tar.gz') for asset in item['assets']))
    asset = next(item for item in release['assets'] if item['name'].endswith('bin-ubuntu-x64.tar.gz'))
    package = DEST / asset['name']
    digest = download(client, asset['browser_download_url'], package, asset['digest'].removeprefix('sha256:'))
    with tarfile.open(package) as archive:
        for member in archive.getmembers():
            path = PurePosixPath(member.name)
            if path.is_absolute() or '..' in path.parts:
                raise RuntimeError('runtime_archive_path_invalid')
            if member.issym() or member.islnk():
                link = PurePosixPath(member.linkname)
                if link.is_absolute() or '..' in link.parts:
                    raise RuntimeError('runtime_archive_link_invalid')
    destination = HOME / 'runtime/reranker-bin'
    destination.mkdir(parents=True, exist_ok=True)
    def linux(path):
        return '/mnt/d/' + str(path.resolve().relative_to('D:/')).replace('\\', '/')
    result = subprocess.run(['wsl.exe', '-d', 'Ubuntu', '-u', 'root', '--exec', 'tar', '-xf',
                             linux(package), '-C', linux(destination)], capture_output=True, timeout=60)
    if result.returncode:
        raise RuntimeError('runtime_archive_extract_failed')
    receipt_file.write_text(json.dumps({'release': release['tag_name'], 'package_sha256': digest,
                           'url': asset['browser_download_url']}), encoding='utf-8')


def main():
    DEST.mkdir(parents=True, exist_ok=True)
    proxy = os.environ.get('HTTPS_PROXY') or os.environ.get('HTTP_PROXY')
    with httpx.Client(proxy=proxy, trust_env=False, follow_redirects=True,
                      timeout=httpx.Timeout(90, connect=20)) as client:
        url = 'https://registry.ollama.ai/v2/library/qwen3-embedding/manifests/0.6b'
        response = client.get(url); response.raise_for_status()
        manifest = response.json()
        for layer in [manifest['config'], *manifest['layers']]:
            digest = layer['digest'].removeprefix('sha256:')
            download(client, 'https://registry.ollama.ai/v2/library/qwen3-embedding/blobs/' + layer['digest'],
                     STORE / 'blobs' / ('sha256-' + digest), digest)
            print(json.dumps({'downloaded': layer['mediaType'], 'bytes': layer['size']}), flush=True)
        target = STORE / 'manifests/registry.ollama.ai/library/qwen3-embedding/0.6b'
        target.parent.mkdir(parents=True, exist_ok=True)
        data = response.content
        if target.exists() and target.read_bytes() != data:
            raise RuntimeError('existing_embedding_manifest_differs')
        target.write_bytes(data)
        repo = 'ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF'
        metadata = client.get('https://huggingface.co/api/models/' + repo + '?blobs=true')
        metadata.raise_for_status(); meta = metadata.json()
        filename = 'qwen3-reranker-0.6b-q8_0.gguf'
        info = next(row for row in meta['siblings'] if row['rfilename'] == filename)
        expected = info['lfs']['sha256']
        digest = download(client, f'https://huggingface.co/{repo}/resolve/{meta["sha"]}/{filename}', DEST / filename, expected)
        modelfile = DEST / 'Modelfile'
        modelfile.write_text('FROM ./' + filename + '\nPARAMETER num_ctx 2048\n', encoding='utf-8')
        install_reranker_runtime(client)
    wsl_path = '/mnt/d/' + str(modelfile.relative_to('D:/')).replace('\\', '/')
    result = subprocess.run(['wsl.exe', '-d', 'Ubuntu', '-u', 'root', '--exec', 'env',
        'OLLAMA_HOST=127.0.0.1:11435', 'OLLAMA_MODELS=/mnt/d/SoftwareProjects/BJUT-agent/work/P3_Intranet/Ollama/models',
        '/usr/local/bin/ollama', 'create', 'bjut-qwen3-reranker:0.6b', '-f', wsl_path],
        capture_output=True, timeout=180)
    if result.returncode:
        raise RuntimeError('local_reranker_import_failed')
    with httpx.Client(trust_env=False, timeout=10) as local:
        tags = local.get('http://127.0.0.1:11435/api/tags').json()['models']
    names = ('qwen3-embedding:0.6b', 'bjut-qwen3-reranker:0.6b')
    models = {m['name']: m['digest'] for m in tags if m['name'] in names}
    if set(models) != set(names):
        raise RuntimeError('retrieval_models_missing')
    receipt = {'models': models, 'embedding_dimensions': 1024, 'reranker_weight_sha256': digest,
               'reranker_revision': meta['sha'], 'embedding_manifest_sha256': hashlib.sha256(data).hexdigest(),
               'downloaded_at': time.time(), 'public_weights_only': True}
    (DEST / 'receipt.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
    print(json.dumps(receipt), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'setup_error': type(error).__name__}), flush=True)
        raise SystemExit(1)
