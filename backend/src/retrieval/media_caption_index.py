"""Sidecar retrieval index for human-authored article media captions.

Keeps the core ``chunks`` table and ``chunk_checksum`` completely unchanged so
existing historical conversation citations remain valid across caption edits.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile

import httpx
import numpy as np
from rank_bm25 import BM25Plus

from documents import media_binding
from integrations.embedding_client import EmbeddingError, dense_provider, unit_vector
from integrations.local_retrieval import EMBED_MODEL, require_personal
from persistence import asset_store
from persistence.storage import connect
from retrieval.vector_cache import digest, init_schema as init_vector_schema, read_vector, store_vector

SIDECAR_VERSION = 'media-captions-local-v1'


def format_media_note(row: dict) -> str:
    label = row.get('original_name') or '正文配图'
    desc = (row.get('manual_description') or '').strip()
    return f'关联配图说明（{label}）：{desc}'


def caption_text(row: dict) -> str:
    title = (row.get('parent_title') or '').strip()
    return f'{title}\n{format_media_note(row)}'.strip()


def _caption_key(row: dict, model_digest: str = '') -> str:
    return digest([
        SIDECAR_VERSION,
        model_digest,
        row.get('id'),
        row.get('parent_document_id'),
        row.get('parent_title') or '',
        (row.get('manual_description') or '').strip(),
    ])


def _bound_chunk_ids(caption: dict, doc_body: str, doc_rows: list[dict]) -> list[int]:
    if not doc_rows:
        return []
    matched = []
    for row in doc_rows:
        if media_binding.match_media_to_span(
            [caption],
            doc_body,
            locator=row.get('locator') or '',
            excerpt=row.get('body') or '',
        ):
            matched.append(row['id'])
    return matched or [doc_rows[0]['id']]


def chunk_notes_map(target, documents: dict, rows: list[dict]) -> dict[int, list[str]]:
    if not target or not documents or not rows or not asset_store.available(target):
        return {}
    captions = [c for c in asset_store.active_media_captions(target) if c['parent_document_id'] in documents]
    if not captions:
        return {}
    by_doc_captions: dict[int, list[dict]] = defaultdict(list)
    for caption in captions:
        by_doc_captions[caption['parent_document_id']].append(caption)
    by_doc_rows: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        if row['document_id'] in by_doc_captions:
            by_doc_rows[row['document_id']].append(row)

    notes_by_chunk: dict[int, list[str]] = defaultdict(list)
    for doc_id, doc_captions in by_doc_captions.items():
        doc_rows = by_doc_rows.get(doc_id) or []
        if not doc_rows:
            continue
        doc_body = documents[doc_id].get('body') or ''
        for caption in doc_captions:
            note = format_media_note(caption)
            for chunk_id in _bound_chunk_ids(caption, doc_body, doc_rows):
                if note not in notes_by_chunk[chunk_id]:
                    notes_by_chunk[chunk_id].append(note)
    return dict(notes_by_chunk)


def notes_for_span(
    target,
    document_id: int,
    body: str,
    *,
    char_start: int | None = None,
    char_end: int | None = None,
    locator: str = '',
    excerpt: str = '',
) -> list[str]:
    if not target or not document_id or not asset_store.available(target):
        return []
    captions = [c for c in asset_store.active_media_captions(target) if c['parent_document_id'] == document_id]
    if not captions:
        return []
    matched = media_binding.match_media_to_span(
        captions,
        body or '',
        char_start=char_start,
        char_end=char_end,
        locator=locator,
        excerpt=excerpt,
    )
    return list(dict.fromkeys(format_media_note(item) for item in matched))


def lexical_chunk_hits(target, query: str, documents: dict, rows: list[dict]) -> list[tuple[int, float]]:
    if not target or not query or not documents or not rows or not asset_store.available(target):
        return []
    captions = [c for c in asset_store.active_media_captions(target) if c['parent_document_id'] in documents]
    if not captions:
        return []
    from retrieval.search import tokens

    q_terms = tokens(query)
    if not q_terms:
        return []
    q_set = set(q_terms)
    corpus = [tokens((row.get('parent_title') or '') + ' ' + (row.get('manual_description') or '')) for row in captions]
    if not any(corpus):
        return []
    scores = BM25Plus(corpus).get_scores(q_terms)
    by_doc_rows: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        by_doc_rows[row['document_id']].append(row)

    best_by_chunk: dict[int, float] = {}
    for caption, score in zip(captions, scores):
        if float(score) <= 0:
            continue
        desc_terms = set(tokens(caption.get('manual_description') or ''))
        if not q_set.intersection(desc_terms):
            continue
        doc_id = caption['parent_document_id']
        doc_body = documents[doc_id].get('body') or ''
        for chunk_id in _bound_chunk_ids(caption, doc_body, by_doc_rows.get(doc_id) or []):
            prev = best_by_chunk.get(chunk_id)
            if prev is None or float(score) > prev:
                best_by_chunk[chunk_id] = float(score)
    return sorted(best_by_chunk.items(), key=lambda item: (-item[1], item[0]))


def sidecar_npz_path(target) -> Path:
    if os.environ.get('BJUT_RUNTIME_ROOT'):
        from retrieval.index_maintenance import directory
        return directory(target) / f'{SIDECAR_VERSION}.npz'
    return Path(target).resolve().parent / f'{SIDECAR_VERSION}.npz'


def _save_local_sidecar(path: Path, asset_ids: list[str], keys: list[str], vectors: np.ndarray, model_digest: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = json.dumps({'version': SIDECAR_VERSION, 'model_digest': model_digest, 'count': len(asset_ids)})
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            np.savez(
                stream,
                meta=meta,
                asset_ids=np.asarray(asset_ids, dtype='<U32'),
                keys=np.asarray(keys, dtype='<U64'),
                vectors=vectors.astype(np.float32, copy=False),
            )
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.replace(path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


def prepare_media_embeddings(target, *, client=None) -> dict:
    """Update sidecar vectors for human-authored media captions; never fail the metadata save."""
    if not asset_store.available(target):
        return {'status': 'ready', 'captions': 0, 'vector': 'not_available'}
    captions = asset_store.active_media_captions(target)
    path = sidecar_npz_path(target)
    if not captions:
        path.unlink(missing_ok=True)
        return {'status': 'ready', 'captions': 0, 'vector': 'empty'}

    from retrieval.evidence_retrieval import DIMENSIONS, _embed, _verify_model, configuration

    cfg = configuration(target) or {}
    provider = cfg.get('dense_provider', dense_provider())
    if provider == 'bailian':
        try:
            from security.cloud_embedding import client_for
            embed_client = client or client_for(target)
            settings = embed_client.settings
            settings.validate()
            namespace = settings.namespace()
            init_vector_schema(target)
            missing: list[tuple[str, str]] = []
            with closing(connect(target)) as c:
                for row in captions:
                    key = _caption_key(row)
                    try:
                        cached = read_vector(c, namespace, 'media_caption', key, settings.dimensions)
                    except EmbeddingError:
                        cached = None
                    if cached is None:
                        missing.append((key, caption_text(row)))
            if missing:
                reply = embed_client.embed([text for _, text in missing], text_type='document')
                if len(reply.vectors) != len(missing):
                    raise EmbeddingError('embedding_invalid_response')
                with closing(connect(target)) as c, c:
                    for (key, _), raw_vec in zip(missing, reply.vectors):
                        vec = unit_vector(raw_vec.tolist() if isinstance(raw_vec, np.ndarray) else raw_vec, settings.dimensions)
                        store_vector(c, namespace, 'media_caption', key, vec)
            return {'status': 'ready', 'captions': len(captions), 'provider': 'bailian', 'computed': len(missing)}
        except Exception as error:
            return {'status': 'degraded', 'captions': len(captions), 'provider': 'bailian', 'reason': getattr(error, 'code', 'media_embedding_degraded')}

    model_digest = cfg.get('model_digest', '')
    if not model_digest:
        return {'status': 'not_configured', 'captions': len(captions), 'vector': 'not_configured'}

    try:
        from retrieval.index_maintenance import cache_batch, cached_vector, vector_cache

        require_personal(target)
        keys = [_caption_key(row, model_digest) for row in captions]
        texts = [caption_text(row) for row in captions]
        available: dict[str, np.ndarray] = {}
        missing_map: dict[str, str] = {}
        with vector_cache(target) as cache:
            for key, text in zip(keys, texts):
                if key in available or key in missing_map:
                    continue
                vec = cached_vector(cache, key, DIMENSIONS)
                if vec is None:
                    missing_map[key] = text
                else:
                    available[key] = vec
            if missing_map:
                with httpx.Client(trust_env=False, follow_redirects=False, timeout=60) as http_client:
                    _verify_model(http_client, model_digest)
                    pending = list(missing_map)
                    for start in range(0, len(pending), 16):
                        batch = pending[start:start + 16]
                        embedded = _embed(http_client, [missing_map[k] for k in batch])
                        _verify_model(http_client, model_digest)
                        cache_batch(cache, batch, embedded)
                        available.update(zip(batch, embedded))
        matrix = np.stack([available[key] for key in keys]).astype(np.float32)
        _save_local_sidecar(path, [row['id'] for row in captions], keys, matrix, model_digest)
        return {'status': 'ready', 'captions': len(captions), 'provider': 'local', 'computed': len(missing_map)}
    except Exception as error:
        return {'status': 'degraded', 'captions': len(captions), 'provider': 'local', 'reason': str(error) or 'media_embedding_degraded'}


def dense_chunk_scores(target, query_vector: np.ndarray, documents: dict, rows: list[dict], cfg: dict) -> dict[int, float]:
    if not target or not documents or not rows or not asset_store.available(target):
        return {}
    captions = [c for c in asset_store.active_media_captions(target) if c['parent_document_id'] in documents]
    if not captions:
        return {}
    path = sidecar_npz_path(target)
    model_digest = cfg.get('model_digest', '')
    if not path.is_file() or not model_digest:
        return {}
    try:
        with np.load(path, allow_pickle=False) as archive:
            meta = json.loads(str(archive['meta']))
            if meta.get('version') != SIDECAR_VERSION or meta.get('model_digest') != model_digest:
                return {}
            asset_ids = archive['asset_ids'].tolist()
            keys = archive['keys'].tolist()
            vectors = archive['vectors']
    except (OSError, ValueError, KeyError, BadZipFile):
        return {}
    if vectors.ndim != 2 or len(asset_ids) != len(vectors) or len(keys) != len(vectors):
        return {}

    vector_by_asset = {
        (aid, key): vec
        for aid, key, vec in zip(asset_ids, keys, vectors)
    }
    by_doc_rows: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        by_doc_rows[row['document_id']].append(row)

    best_by_chunk: dict[int, float] = {}
    for caption in captions:
        vec = vector_by_asset.get((caption['id'], _caption_key(caption, model_digest)))
        if vec is None or vec.shape != query_vector.shape:
            continue
        sim = float(vec @ query_vector)
        doc_id = caption['parent_document_id']
        doc_body = documents[doc_id].get('body') or ''
        for chunk_id in _bound_chunk_ids(caption, doc_body, by_doc_rows.get(doc_id) or []):
            prev = best_by_chunk.get(chunk_id)
            if prev is None or sim > prev:
                best_by_chunk[chunk_id] = sim
    return best_by_chunk


def cloud_dense_chunk_scores(target, query: str, documents: dict, rows: list[dict], *, client=None) -> dict[int, float]:
    if not target or not documents or not rows or not asset_store.available(target):
        return {}
    captions = [c for c in asset_store.active_media_captions(target) if c['parent_document_id'] in documents]
    if not captions:
        return {}
    try:
        from security.cloud_embedding import client_for
        embed_client = client or client_for(target)
        settings = embed_client.settings
        settings.validate()
        namespace = settings.namespace()
        init_vector_schema(target)
        vecs: dict[str, np.ndarray] = {}
        with closing(connect(target)) as c:
            for caption in captions:
                key = _caption_key(caption)
                vec = read_vector(c, namespace, 'media_caption', key, settings.dimensions)
                if vec is not None:
                    vecs[caption['id']] = vec
        if not vecs:
            return {}
        q_reply = embed_client.embed([query], text_type='query')
        if not q_reply.vectors:
            return {}
        q_vec = unit_vector(
            q_reply.vectors[0].tolist() if isinstance(q_reply.vectors[0], np.ndarray) else q_reply.vectors[0],
            settings.dimensions,
        )
    except Exception:
        return {}

    by_doc_rows: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        by_doc_rows[row['document_id']].append(row)
    best_by_chunk: dict[int, float] = {}
    for caption in captions:
        vec = vecs.get(caption['id'])
        if vec is None:
            continue
        sim = float(vec @ q_vec)
        doc_id = caption['parent_document_id']
        doc_body = documents[doc_id].get('body') or ''
        for chunk_id in _bound_chunk_ids(caption, doc_body, by_doc_rows.get(doc_id) or []):
            prev = best_by_chunk.get(chunk_id)
            if prev is None or sim > prev:
                best_by_chunk[chunk_id] = sim
    return best_by_chunk
