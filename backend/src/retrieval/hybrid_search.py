"""Personal-space parent retrieval. Existing source chunks remain immutable."""
from collections import defaultdict
from contextlib import closing
import json
import re
import time

import numpy as np
from rank_bm25 import BM25Plus

from integrations import local_retrieval as local
from retrieval.search import load_snapshot, make_hit, tokens, validate_evidence
from persistence.storage import connect
from persistence.storage import DEFAULT_DB_PATH
from integrations.llm_client import ModelError


def units_for(documents, rows):
    """Group continuous source paragraphs/page windows, keeping base citations."""
    groups = defaultdict(list)
    for row in rows:
        groups[(row['document_id'], row.get('page_number'))].append(row)
    units = []
    for (doc_id, page), group in groups.items():
        doc = documents[doc_id]; pieces = []; seen = set()
        for row in group:
            text = row['body'].strip()
            if text == doc['title'].strip() or text in seen:
                continue
            seen.add(text)
            for start in range(0, len(text), 850):
                pieces.append((text[start:start + 1000], row))
        buffer, size = [], 0
        def emit(buffer):
            text = doc['title'] + '\n' + '\n\n'.join(text for text, _ in buffer)
            base = buffer[0][1]
            key = local.digest([local.VERSION, doc_id, doc['content_fingerprint'],
                                doc.get('status_revision', 0), page, text])
            units.append({'key': key, 'text': text, 'base': base, 'document_id': doc_id,
                          'tokens': tokens(text)})
        for piece in pieces:
            if buffer and size + len(piece[0]) > 1150:
                emit(buffer)
                buffer = [buffer[-1]] if len(buffer[-1][0]) < 250 else []
                size = sum(len(text) for text, _ in buffer)
            buffer.append(piece); size += len(piece[0])
        if buffer:
            emit(buffer)
    return units


def prepare_index(target):
    local.require_personal(target)
    state, documents, rows, _ = load_snapshot(target)
    units = units_for(documents, rows)
    ns = local.namespace()
    if units:
        _, keys = local.embed(target, [unit['text'] for unit in units])
        for unit, key in zip(units, keys):
            unit['vector_key'] = key
    # Revalidate entire source manifest after potentially long model operations.
    current, _, _, _ = load_snapshot(target)
    if current['checksum'] != state['checksum']:
        raise ModelError('sources_changed')
    with closing(connect(target)) as c, c:
        c.execute('INSERT INTO embedding_index_state(namespace,status,source_checksum,error) VALUES(?,?,?,NULL) '
                  'ON CONFLICT(namespace) DO UPDATE SET status=excluded.status,source_checksum=excluded.source_checksum,error=NULL',
                  (ns, 'ready', state['checksum']))
    return {'documents': len(documents), 'units': len(units), 'source_checksum': state['checksum'], 'namespace': ns}


def fuse(lexical, dense, maximum=40):
    scores = {}
    for route in (lexical[:20], dense[:20]):
        for rank, index in enumerate(route, 1):
            scores[index] = scores.get(index, 0) + 1 / (60 + rank)
    return sorted(scores, key=lambda i: (-scores[i], i))[:maximum], scores


def dense_candidates(query, target, documents, rows):
    """Reuse pinned local vectors; return passage-backed document candidates.

    Only the caller's current, permission-checked source keys are searched.
    Parent reading and answer generation remain the grounded-QA path.
    """
    local.require_personal(target)
    units=units_for(documents,rows)
    if not units:return {},{'dense_candidates':0,'dense_documents':0,'units':0}
    _,keys=local.embed(target,[unit['text'] for unit in units])
    vector,_=local.embed(target,[query],kind='query')
    raw=json.dumps(vector[0].tolist());ns=local.namespace()
    from persistence.postgres_store import engine_for
    with engine_for(str(target.resolve())).connect() as c:
        matches=c.exec_driver_sql('''SELECT cache_key,1-(embedding <=> %s::vector) AS score
            FROM p1_vectors WHERE namespace=%s AND kind='document' AND cache_key=ANY(%s)
            ORDER BY embedding <=> %s::vector,cache_key LIMIT 20''',(raw,ns,keys,raw)).all()
    positions={key:unit for key,unit in zip(keys,units)}
    found={}
    for key,score in matches:
        unit=positions[key];doc_id=unit['document_id']
        if doc_id not in found:found[doc_id]={'score':float(score),'base':unit['base']}
    if not matches:raise ModelError('local_retrieval_index_invalid')
    return found,{'dense_candidates':len(matches),'dense_documents':len(found),'units':len(units),
                  'embedding_model':local.EMBED_MODEL,'dimensions':1024,'ranking':'pgvector_cosine'}


def search(query, target, limit=5, **_kwargs):
    if not isinstance(query, str) or not query.strip() or len(query) > 1000 or not 1 <= limit <= 20:
        raise ValueError('Invalid local retrieval input')
    started = time.monotonic()
    local.require_personal(target)
    state, documents, rows, _ = load_snapshot(target)
    units = units_for(documents, rows)
    result = {'kind': 'retrieval', 'query': query, 'indexed_at': state['built_at'], 'hits': [],
              'status': 'no_results', 'retrieval_mode': 'hybrid', 'embedding_status': 'ready',
              'message': '本地关键词与语义混合检索，已执行相关性重排序。', 'embedding_usage': {}}
    if not units:
        return result
    ns = local.namespace()
    # Verify/calculate only missing vectors. Content/version-keyed reuse survives restarts.
    vectors, keys = local.embed(target, [unit['text'] for unit in units])
    query_vector, _ = local.embed(target, [query], kind='query')
    # Ranking is performed by PostgreSQL/pgvector, not an in-memory substitute.
    from persistence.postgres_store import engine_for
    with engine_for(str(target.resolve())).connect() as c:
        dense_rows = c.exec_driver_sql('''SELECT cache_key, 1-(embedding <=> %s::vector) AS score
            FROM p1_vectors WHERE namespace=%s AND kind='document' AND cache_key=ANY(%s)
            ORDER BY embedding <=> %s::vector,cache_key LIMIT 20''',
            (json.dumps(query_vector[0].tolist()), ns, keys, json.dumps(query_vector[0].tolist()))).all()
    positions = {key: i for i, key in enumerate(keys)}
    dense = [positions[key] for key, _ in dense_rows]
    lexical_scores = BM25Plus([unit['tokens'] for unit in units]).get_scores(tokens(query))
    query_terms = set(tokens(query))
    lexical = sorted((i for i, unit in enumerate(units) if query_terms.intersection(unit['tokens'])),
                     key=lambda i: (-lexical_scores[i], i))[:20]
    candidates, rrf = fuse(lexical, dense)
    # CPU reranking is the bottleneck on the 6GB laptop. Keep document
    # diversity before the costly stage, then at most two windows per document.
    diverse, per_document = [], {}
    for index in candidates:
        doc = units[index]['document_id']
        if per_document.get(doc, 0) < 2:
            diverse.append(index)
            per_document[doc] = per_document.get(doc, 0) + 1
        if len(diverse) == 16:
            break
    candidates = diverse
    scores = local.rerank(target, query, [units[i]['text'] for i in candidates])
    ranked = sorted(zip(candidates, scores), key=lambda pair: (-pair[1], -rrf[pair[0]], pair[0]))
    # A document's best passage determines rank; repeated hits do not multiply it.
    selected, seen = [], set()
    best = ranked[0][1] if ranked else 0
    for index, score in ranked:
        unit = units[index]; doc = documents[unit['document_id']]
        if unit['document_id'] in seen or score < max(0.05, best * 0.2):
            continue
        years = re.findall(r'20\d{2}', query)
        if years and not any(year in doc['title'] + unit['text'] for year in years):
            continue
        seen.add(unit['document_id'])
        hit = make_hit(unit['base'], doc, score, target)
        hit['retrieval_rank'] = {'rerank': round(score, 6), 'rrf': round(rrf[index], 6),
                                 'unit_sha256': unit['key']}
        selected.append(hit)
        if len(selected) >= min(limit, 5):
            break
    result.update(hits=selected, status='ok' if selected else 'no_results')
    result['pipeline'] = {'version': local.VERSION, 'lexical_candidates': len(lexical),
                          'dense_candidates': len(dense), 'reranked_candidates': len(candidates),
                          'selected_documents': len(selected), 'collection_complete': False,
                          'elapsed_ms': int((time.monotonic() - started) * 1000)}
    validate_evidence(result, target)
    return result


def install():
    from agent import rag_agent
    from retrieval import search as retrieval
    original = retrieval.search
    def scoped(query, target=DEFAULT_DB_PATH, limit=5, **kwargs):
        from security.data_domains import policy
        value = policy(target)
        if value and value['data_domain'] == 'internal_personal':
            return search(query, target, limit, **kwargs)
        return original(query, target, limit, **kwargs)
    retrieval.search = scoped
    rag_agent.search = scoped
