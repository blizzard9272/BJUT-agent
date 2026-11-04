"""Pinned loopback Embedding/reranker; durable receipts, no cloud fallback."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import json
import math
import threading
import time

import httpx
import numpy as np

from integrations.llm_client import ModelError
from agent.rag_steps import current_step, timeout_seconds, read_limited
from persistence.storage import connect

from core.paths import runtime_root
ENDPOINT = 'http://127.0.0.1:11435'
EMBED_MODEL = 'qwen3-embedding:0.6b'
RERANK_MODEL = 'bjut-qwen3-reranker:0.6b'
VERSION = 'p33-parent-hybrid-v1'
LOCK = threading.RLock()


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def configuration():
    try:
        receipt = json.loads((runtime_root() / 'models/retrieval/receipt.json').read_text('utf-8'))
        if set(receipt['models']) != {EMBED_MODEL, RERANK_MODEL}:
            raise ValueError()
        return receipt
    except (OSError, ValueError, KeyError):
        raise ModelError('local_retrieval_models_missing') from None


def namespace():
    return json.dumps(['p33-local-dense-v1', EMBED_MODEL, 1024,
                       configuration()['models'][EMBED_MODEL], VERSION], separators=(',', ':'))


def verify_embedding_model():
    cfg=configuration()
    with httpx.Client(trust_env=False,follow_redirects=False,timeout=5) as client:
        response=client.get(ENDPOINT+'/api/tags')
        response.raise_for_status()
        model=next((m for m in response.json().get('models',[]) if m['name']==EMBED_MODEL),None)
    if not model or model['digest']!=cfg['models'][EMBED_MODEL]:
        raise ModelError('local_retrieval_model_changed')


def require_personal(target):
    from security.data_domains import policy
    value = policy(target)
    if not value or value['data_domain'] != 'internal_personal' or value['external_allowed']:
        raise ModelError('local_retrieval_scope_invalid')


def read_cache(target, ns, kind, key):
    with closing(connect(target)) as c:
        row = c.execute('SELECT vector_json,checksum FROM embedding_cache WHERE namespace=? AND kind=? AND cache_key=?',
                        (ns, kind, key)).fetchone()
    if not row:
        return None
    if digest([ns, kind, key, row['vector_json']]) != row['checksum']:
        raise ModelError('local_retrieval_cache_invalid')
    return json.loads(row['vector_json'])


def write_cache(target, ns, kind, key, value, *, vector=False):
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    checksum = digest([ns, kind, key, raw])
    with closing(connect(target)) as c, c:
        c.execute('INSERT INTO embedding_cache VALUES(?,?,?,?,?) ON CONFLICT(namespace,kind,cache_key) DO UPDATE SET vector_json=excluded.vector_json,checksum=excluded.checksum',
                  (ns, kind, key, raw, checksum))
        if vector:
            c.execute('''INSERT INTO p1_vectors(namespace,kind,cache_key,raw_vector_json,cache_checksum,embedding)
                VALUES(?,?,?,?,?,?::vector) ON CONFLICT(namespace,kind,cache_key) DO UPDATE SET
                raw_vector_json=excluded.raw_vector_json,cache_checksum=excluded.cache_checksum,embedding=excluded.embedding''',
                (ns, kind, key, raw, checksum, raw))


def request(target, path, payload):
    require_personal(target)
    cfg = configuration(); model = payload['model']
    if model not in cfg['models'] or path not in {'/api/embed', '/reranking'}:
        raise ModelError('local_retrieval_route_invalid')
    ns = 'p33-local-inference-v1'; key = digest([cfg['models'][model], path, payload])
    step = current_step.get()
    with LOCK:
        cached = read_cache(target, ns, 'receipt', key)
        if cached and cached['status'] == 'settled':
            return cached['response']
        if cached and (not step or step.get('attempt', 1) <= cached.get('attempt', 1)):
            raise ModelError('local_retrieval_uncertain')
        from integrations.local_model import _single
        if not _single.acquire(blocking=False):
            raise ModelError('local_model_busy')
        receipt = {'status': 'started', 'model': model, 'path': path, 'payload_sha256': digest(payload),
                   'attempt': step.get('attempt', 1) if step else 1,
                   'request_id': step.get('request_id') if step else None, 'started_at': time.time()}
        try:
            with httpx.Client(trust_env=False, follow_redirects=False,
                              timeout=httpx.Timeout(timeout_seconds(120), connect=3)) as client:
                tags = client.get(ENDPOINT + '/api/tags')
                tags.raise_for_status()
                found = next((m for m in tags.json().get('models', []) if m['name'] == model), None)
                if not found or found['digest'] != cfg['models'][model]:
                    raise ModelError('local_retrieval_model_changed')
                if path == '/reranking':
                    props = client.get('http://127.0.0.1:18107/props')
                    from integrations.reranker_runtime import linux
                    expected_path = linux(runtime_root() / 'models/retrieval/qwen3-reranker-0.6b-q8_0.gguf')
                    runtime = json.loads((runtime_root() / 'models/retrieval/runtime-receipt.json').read_text('utf-8'))
                    if (props.status_code != 200 or props.json().get('model_path') != expected_path
                            or not str(props.json().get('build_info', '')).startswith(runtime['release'] + '-')):
                        raise ModelError('local_retrieval_model_changed')
                    for passage in payload['documents']:
                        tokenized = client.post('http://127.0.0.1:18107/tokenize',
                            json={'content': payload['query'] + '\n' + passage})
                        if tokenized.status_code != 200 or len(tokenized.json().get('tokens', [])) > 1800:
                            raise ModelError('local_reranker_input_limit')
                write_cache(target, ns, 'receipt', key, receipt)
                endpoint = 'http://127.0.0.1:18107' if path == '/reranking' else ENDPOINT
                with client.stream('POST', endpoint + path, json=payload) as response:
                    if response.status_code != 200:
                        raise ModelError('local_retrieval_unavailable')
                    result = json.loads(read_limited(response, 2_000_000, 'local_retrieval_invalid_response'))
                if result.get('remote_model') or result.get('remote_host'):
                    raise ModelError('local_retrieval_route_invalid')
            receipt.update(status='settled', ended_at=time.time(), response=result)
            write_cache(target, ns, 'receipt', key, receipt)
            return result
        except Exception as error:
            receipt.update(status='uncertain', ended_at=time.time())
            write_cache(target, ns, 'receipt', key, receipt)
            if isinstance(error, ModelError):
                raise
            raise ModelError('local_retrieval_unavailable') from None
        finally:
            _single.release()


def embed(target, texts, *, kind='document'):
    ns = namespace()
    keys = [digest([VERSION, kind, text]) for text in texts]
    found = [read_cache(target, ns, kind, key) for key in keys]
    missing = [i for i, value in enumerate(found) if value is None]
    for start in range(0, len(missing), 8):
        batch = missing[start:start + 8]
        values = [texts[i] if kind == 'document' else
                  'Instruct: Given a campus question, retrieve relevant university notices and documents.\nQuery: ' + texts[i]
                  for i in batch]
        result = request(target, '/api/embed', {'model': EMBED_MODEL, 'input': values,
                         'truncate': False, 'dimensions': 1024, 'keep_alive': '2m',
                         'options': {'num_ctx': 2048, 'num_batch': 128}})
        vectors = result.get('embeddings', [])
        if len(vectors) != len(batch):
            raise ModelError('local_retrieval_invalid_vector')
        for i, value in zip(batch, vectors):
            array = np.asarray(value, dtype=float)
            if array.shape != (1024,) or not np.all(np.isfinite(array)) or np.linalg.norm(array) < 1e-8:
                raise ModelError('local_retrieval_invalid_vector')
            value = (array / np.linalg.norm(array)).tolist()
            write_cache(target, ns, kind, keys[i], value, vector=kind == 'document')
            found[i] = value
    return np.asarray(found), keys


def rerank(target, query, passages):
    if not passages:
        return []
    if len(passages) > 40 or any(len(text) > 1900 for text in passages):
        raise ModelError('local_reranker_input_limit')
    result = request(target, '/reranking', {'model': RERANK_MODEL, 'query': query,
                     'documents': passages, 'top_n': len(passages)})
    rows = result.get('results', [])
    if (len(rows) != len(passages) or {row.get('index') for row in rows} != set(range(len(passages)))):
        raise ModelError('local_reranker_invalid_response')
    ordered = sorted(rows, key=lambda row: row['index'])
    scores = [row['relevance_score'] for row in ordered]
    if any(not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1 for value in scores):
        raise ModelError('local_reranker_invalid_response')
    return scores
