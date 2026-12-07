"""Chunk-level recall against a version-bound, loopback-only Dense index."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from time import perf_counter
from zipfile import BadZipFile

import httpx
import numpy as np
from rank_bm25 import BM25Plus

from integrations.local_retrieval import EMBED_MODEL, ENDPOINT
from integrations.embedding_client import dense_provider, EmbeddingError
from retrieval.search import IndexUnavailable, load_snapshot, tokens
from retrieval.vector_cache import digest

VERSION = 'chunk-rrf-evidence-v1'
WIDTH = 50
DIMENSIONS = 1024
QUERY_PREFIX = 'Instruct: Given a campus question, retrieve relevant university notices and documents.\nQuery: '
LEGACY_INPUT_SPEC = {'version': 'raw-chunk-body-v1', 'document_prefix': '', 'truncate': False,
                     'num_ctx': 2048, 'num_batch': 128, 'normalization': 'l2-float32'}
INPUT_SPEC = dict(LEGACY_INPUT_SPEC)
loopback_embedding = ContextVar('evidence_loopback_embedding', default=False)


def configuration(target):
    filename = os.environ.get('BJUT_RUNTIME_FILE')
    if not filename:
        return None
    runtime = json.loads(Path(filename).read_text('utf-8'))
    if Path(runtime['target']).resolve() != Path(target).resolve():
        return None
    return runtime.get('evidence_retrieval')


def index_path():
    from core.paths import runtime_root
    return runtime_root() / 'retrieval' / (VERSION + '.npz')


def retrieval_parameters(cfg):
    defaults = {'bm25_top_k': 10, 'dense_top_k': 10, 'rrf_top_k': 16, 'rrf_constant': 60}
    values = {key: cfg.get(key, value) for key, value in defaults.items()}
    if any(type(value) is not int or not 1 <= value <= (1000 if key == 'rrf_constant' else 50)
           for key, value in values.items()):
        raise ValueError('retrieval_parameters_invalid')
    return values


def reciprocal_rank(lexical, dense, *, bm25_top_k=WIDTH, dense_top_k=WIDTH,
                    rrf_top_k=WIDTH, rrf_constant=60):
    # Keep historical helper defaults for frozen Top50 experiment replay.
    # Daily recall passes its explicit, independently configured limits below.
    scores = {}
    for route, limit in ((lexical, bm25_top_k), (dense, dense_top_k)):
        for rank, chunk_id in enumerate(dict.fromkeys(route), 1):
            if rank > limit:
                break
            scores[chunk_id] = scores.get(chunk_id, 0) + 1 / (rrf_constant + rank)
    return [(chunk_id, scores[chunk_id]) for chunk_id in
            sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))[:rrf_top_k]]


def _lexical(query, documents, rows, *, target=None):
    terms = tokens(query)
    if not terms or not rows:
        return []
    titles = {doc_id: tokens(doc['title']) for doc_id, doc in documents.items()}
    corpus = [titles[row['document_id']] + json.loads(row['tokens_json'])
              for row in rows]
    scores = BM25Plus(corpus).get_scores(terms)
    query_terms = set(terms)
    score_by_id = {row['id']: float(score) for row, score, passage in zip(rows, scores, corpus)
                   if query_terms.intersection(passage)}
    if target is not None:
        from retrieval import media_caption_index
        for chunk_id, mscore in media_caption_index.lexical_chunk_hits(target, query, documents, rows):
            if mscore > score_by_id.get(chunk_id, -1.0):
                score_by_id[chunk_id] = mscore
    ranked = [(-score, chunk_id) for chunk_id, score in score_by_id.items()]
    return [chunk_id for _, chunk_id in sorted(ranked)[:WIDTH]]


def _embed(client, texts, *, keep_alive='2m'):
    response = client.post(ENDPOINT + '/api/embed', json={
        'model': EMBED_MODEL, 'input': texts, 'truncate': INPUT_SPEC['truncate'], 'dimensions': DIMENSIONS,
        'keep_alive': keep_alive, 'options': {key: INPUT_SPEC[key] for key in ('num_ctx', 'num_batch')}})
    response.raise_for_status()
    result = response.json()
    if result.get('remote_model') or result.get('remote_host') or result.get('model') != EMBED_MODEL:
        raise ValueError('dense_model_mismatch')
    vectors = np.asarray(result['embeddings'], dtype=np.float32)
    if vectors.shape != (len(texts), DIMENSIONS) or not np.isfinite(vectors).all():
        raise ValueError('dense_vector_invalid')
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if np.any(norms < 1e-8):
        raise ValueError('dense_vector_invalid')
    return vectors / norms


def _verify_model(client, model_digest):
    response = client.get(ENDPOINT + '/api/tags')
    response.raise_for_status()
    if not any(row['name'] == EMBED_MODEL and row['digest'] == model_digest
               for row in response.json()['models']):
        raise ValueError('dense_model_mismatch')


def _manifest(state, model_digest):
    return {'version': VERSION, 'source_checksum': state['checksum'],
            'source_manifest': digest(json.loads(state['manifest'])), 'model': EMBED_MODEL,
            'model_digest': model_digest, 'dimensions': DIMENSIONS, 'input_spec': INPUT_SPEC}


@lru_cache(maxsize=1)
def _load_index(path, identity):
    with np.load(path, allow_pickle=False) as archive:
        manifest = json.loads(str(archive['manifest']))
        ids, vectors = archive['ids'], archive['vectors']
    if (ids.ndim != 1 or len(set(ids.tolist())) != len(ids) or
            vectors.shape != (len(ids), DIMENSIONS) or not np.isfinite(vectors).all() or
            not np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-5) or
            manifest.pop('matrix_digest', None) != _matrix_digest(ids, vectors)):
        raise ValueError('dense_index_invalid')
    return manifest, ids, vectors


def _matrix_digest(ids, vectors):
    from hashlib import sha256
    checksum = sha256(ids.tobytes())
    checksum.update(vectors.tobytes())
    return checksum.hexdigest()


def prepare_index(target, *, force=False):
    """Reuse exact inputs, binding vectors to the current version and locator."""
    from retrieval.index_maintenance import maintenance_lock, write_status
    cfg = configuration(target) or {}
    started = perf_counter()
    with maintenance_lock(target):
        if cfg.get('dense_provider', dense_provider()) == 'bailian':
            from retrieval.cloud_retrieval import prepare_index as prepare_cloud
            write_status(target, status='building', phase='dense', provider='bailian')
            try:
                # Existing consent and budgets govern the separate cloud namespace.
                result = prepare_cloud(target)
                result = dict(result, provider='bailian', elapsed_ms=round((perf_counter() - started) * 1000, 2))
                write_status(target, **result)
                return result
            except Exception as error:
                reason = getattr(error, 'code', 'embedding_update_failed')
                if not isinstance(reason, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,79}', reason):
                    reason = 'embedding_update_failed'
                write_status(target, status='degraded', reason=reason, provider='bailian')
                raise EmbeddingError(reason) from None
        write_status(target, status='building', phase='dense', computed=0, reused=0)
        scope = loopback_embedding.set(True)
        try:
            result = _prepare_index(target, force=force, started=started)
            write_status(target, **result)
            return result
        except Exception as error:
            reason = ('dense_sources_changed' if isinstance(error, IndexUnavailable) else
                      str(error) if re.fullmatch(r'dense_[a-z_]+', str(error)) else 'dense_update_failed')
            write_status(target, status='degraded', reason=reason,
                         elapsed_ms=round((perf_counter() - started) * 1000, 2))
            raise ValueError(reason) from error
        finally:
            loopback_embedding.reset(scope)


def _prepare_index(target, *, force, started):
    from integrations.local_retrieval import require_personal
    from retrieval.index_maintenance import vector_cache, cached_vector, cache_batch, write_status
    require_personal(target)
    model_digest = (configuration(target) or {}).get('model_digest', '')
    if not re.fullmatch(r'[a-f0-9]{64}', model_digest):
        raise ValueError('dense_model_pin_missing')
    state, _, rows, _ = load_snapshot(target, validate_scope=True)
    ids = np.asarray([row['id'] for row in rows], dtype=np.int64)
    vectors = np.empty((len(ids), DIMENSIONS), dtype=np.float32)
    keys = [digest([EMBED_MODEL, model_digest, DIMENSIONS, INPUT_SPEC, row['body']]) for row in rows]
    missing, available = {}, {}
    computed = reused = 0
    with vector_cache(target) as cache:
        for key, row in zip(keys, rows):
            if key in available or key in missing:
                continue
            vector = None if force else cached_vector(cache, key, DIMENSIONS)
            if vector is None:
                missing[key] = row['body']
            else:
                available[key] = vector
        if not force and missing:
            # Old archives have no input keys. Adopt them only when the ENTIRE
            # source snapshot and IDs still match; never guess from a reused ID.
            try:
                path = index_path(); stat = path.stat()
                previous, old_ids, old_vectors = _load_index(path, (stat.st_size, stat.st_mtime_ns))
                expected = _manifest(state, model_digest)
                legacy = {key: value for key, value in expected.items() if key != 'input_spec'}
                compatible = (previous == expected or
                              (previous == legacy and INPUT_SPEC == LEGACY_INPUT_SPEC and DIMENSIONS == 1024))
                if compatible and old_ids.tolist() == ids.tolist():
                    adopted = {key: vector for key, vector in zip(keys, old_vectors) if key in missing}
                    cache_batch(cache, list(adopted), list(adopted.values()))
                    available.update(adopted)
                    for key in adopted:
                        del missing[key]
            except (OSError, ValueError, KeyError, TypeError, BadZipFile):
                pass  # Recompute if the archive cannot prove exact input identity.
        reused = sum(key in available for key in keys)
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=180) as client:
            _verify_model(client, model_digest)
            pending = list(missing)
            for start in range(0, len(pending), 16):
                batch = pending[start:start + 16]
                embedded = _embed(client, [missing[key] for key in batch])
                _verify_model(client, model_digest)
                cache_batch(cache, batch, embedded)
                available.update(zip(batch, embedded))
                computed += len(batch)
                write_status(target, status='building', phase='dense', chunks=len(ids),
                             computed=computed, reused=reused)
            _verify_model(client, model_digest)
        for position, key in enumerate(keys):
            vectors[position] = available[key]
    manifest = _manifest(state, model_digest)
    current, _, current_rows, _ = load_snapshot(target, validate_scope=True)
    if (_manifest(current, model_digest) != manifest
            or [row['id'] for row in current_rows] != ids.tolist()):
        raise ValueError('dense_sources_changed')
    path = index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest['matrix_digest'] = _matrix_digest(ids, vectors)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            np.savez(stream, manifest=json.dumps(manifest), ids=ids, vectors=vectors)
            stream.flush(); os.fsync(stream.fileno()); stream.close()
            stat = temporary.stat()
            _load_index(temporary, (stat.st_size, stat.st_mtime_ns))
            latest, _, latest_rows, _ = load_snapshot(target, validate_scope=True)
            if (_manifest(latest, model_digest) != _manifest(state, model_digest)
                    or [row['id'] for row in latest_rows] != ids.tolist()):
                raise ValueError('dense_sources_changed')
            temporary.replace(path)
            _load_index.cache_clear()
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)
    return {'status': 'ready', 'chunks': len(ids), 'version': VERSION,
            'computed': computed, 'reused': reused,
            'deduplicated': len(ids) - reused - computed,
            'elapsed_ms': round((perf_counter() - started) * 1000, 2)}


def _dense(query, rows, state, full_ids, cfg, *, target=None, documents=None):
    model_digest = cfg.get('model_digest', '')
    if not re.fullmatch(r'[a-f0-9]{64}', model_digest):
        return [], 'dense_model_pin_missing'
    path = index_path()
    try:
        stat = path.stat()
        manifest, ids, vectors = _load_index(path, (stat.st_size, stat.st_mtime_ns))
        if manifest != _manifest(state, model_digest) or ids.tolist() != full_ids:
            return [], 'dense_index_stale'
    except FileNotFoundError:
        return [], 'dense_index_missing'
    except (OSError, ValueError, KeyError, TypeError, BadZipFile):
        return [], 'dense_index_invalid'
    from agent.rag_steps import timeout_seconds
    scope = loopback_embedding.set(True)
    try:
        with httpx.Client(trust_env=False, follow_redirects=False,
                          timeout=httpx.Timeout(timeout_seconds(180), connect=2)) as client:
            _verify_model(client, model_digest)
            query_vector = _embed(client, [QUERY_PREFIX + query], keep_alive='10m')[0]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return [], 'dense_query_unavailable'
    finally:
        loopback_embedding.reset(scope)
    eligible = np.isin(ids, [row['id'] for row in rows])
    scores = vectors[eligible] @ query_vector
    score_by_id = {int(cid): float(score) for cid, score in zip(ids[eligible].tolist(), scores.tolist())}
    if target is not None and documents is not None:
        from retrieval import media_caption_index
        for cid, sim in media_caption_index.dense_chunk_scores(target, query_vector, documents, rows, cfg).items():
            if sim > score_by_id.get(cid, -1.0):
                score_by_id[cid] = sim
    ranked = sorted(((-score, cid) for cid, score in score_by_id.items()))[:WIDTH]
    return [chunk_id for _, chunk_id in ranked], None


def _cloud_dense(query, rows, state, target, *, documents=None):
    if target is None:
        return [], 'embedding_scope_missing'
    from integrations.llm_client import ModelError
    from security.cloud_embedding import client_for
    from retrieval.vector_cache import semantic_scores
    try:
        scores, _ = semantic_scores(query, target, rows, state['checksum'], client_for(target))
        eligible = {row['id'] for row in rows}
        score_by_id = {cid: float(score) for cid, score in scores.items() if cid in eligible}
        if documents is not None:
            from retrieval import media_caption_index
            for cid, sim in media_caption_index.cloud_dense_chunk_scores(target, query, documents, rows).items():
                if cid in eligible and sim > score_by_id.get(cid, -1.0):
                    score_by_id[cid] = sim
        ranked = sorted(((-score, cid) for cid, score in score_by_id.items()))[:WIDTH]
        return [cid for _, cid in ranked], None
    except (EmbeddingError, ModelError) as error:
        return [], error.code
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return [], 'embedding_unavailable'


def recall(query, documents, rows, state, full_ids, cfg, *, target=None):
    parameters = retrieval_parameters(cfg)

    def timed(call, *args, **kwargs):
        started = perf_counter()
        return call(*args, **kwargs), round((perf_counter() - started) * 1000, 2)

    provider = cfg.get('dense_provider', dense_provider())
    with ThreadPoolExecutor(max_workers=2) as executor:
        keyword = executor.submit(timed, _lexical, query, documents, rows, target=target)
        if not rows:
            (dense, reason), dense_ms = ([], 'no_eligible_chunks'), 0
        elif provider == 'bailian':
            (dense, reason), dense_ms = timed(_cloud_dense, query, rows, state, target, documents=documents)
        else:
            (dense, reason), dense_ms = timed(_dense, query, rows, state, full_ids, cfg, target=target, documents=documents)
        lexical, bm25_ms = keyword.result()
    started = perf_counter()
    lexical = lexical[:parameters['bm25_top_k']]
    dense = dense[:parameters['dense_top_k']]
    ranked = reciprocal_rank(lexical, dense, **parameters)
    return ranked, {'mode': 'hybrid_chunk_rrf' if not reason else 'bm25_chunk',
                    'embedding_status': 'degraded' if reason else 'ready',
                    'embedding_error': reason, 'reranker': None,
                    'embedding_provider': provider,
                    'embedding_model': 'text-embedding-v4' if provider == 'bailian' else EMBED_MODEL,
                    'bm25_candidates': len(lexical), 'dense_candidates': len(dense),
                    'fused_candidates': len(ranked), 'retrieval_parameters': parameters, 'bm25_ms': bm25_ms, 'dense_ms': dense_ms,
                    'rrf_ms': round((perf_counter() - started) * 1000, 2)}


if __name__ == '__main__':
    from core.paths import Paths
    try:
        print(json.dumps(prepare_index(Paths.load().target)))
    except Exception as error:
        code = str(error) if re.fullmatch(r'dense_[a-z_]+', str(error)) else type(error).__name__
        print(json.dumps({'status': 'failed', 'error': code}))
        raise SystemExit(1) from None
