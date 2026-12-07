"""Cloud dense evidence for the existing parent-reading/RRF retrieval pipeline."""
from contextlib import closing
import sqlite3

from integrations.embedding_client import EmbeddingError
from integrations.llm_client import ModelError
from persistence.storage import connect
from security.cloud_embedding import client_for, configuration
from security.cloud_scope import allowed_document_ids, material_scope
from retrieval.search import load_snapshot
from retrieval.vector_cache import sync_index, semantic_scores


def enabled(target):
    cfg=configuration(target)
    return bool(cfg and cfg.get('retrieval_mode','hybrid')=='hybrid')


def prepare_index(target,client=None,*,max_batches=None):
    state,documents,rows,_=load_snapshot(target)
    return sync_index(target,rows,documents,state['checksum'],client or client_for(target),max_batches=max_batches)


def index_status(target, state):
    """Read the selected cloud namespace, never infer readiness from local NPZ."""
    try:
        settings = client_for(target).settings
        with closing(connect(target)) as connection:
            row = connection.execute('SELECT status,source_checksum FROM embedding_index_state WHERE namespace=?',
                                     (settings.namespace(),)).fetchone()
        if not row or row['status'] != 'ready' or row['source_checksum'] != state['checksum']:
            raise EmbeddingError('embedding_index_unavailable')
        return {'status': 'ready', 'bm25_status': 'ready', 'provider': 'bailian', 'model': settings.model, 'reason': None}
    except (EmbeddingError, ModelError) as error:
        return {'status': 'degraded', 'bm25_status': 'ready', 'provider': 'bailian', 'reason': error.code}
    except (OSError, sqlite3.Error):
        return {'status': 'degraded', 'bm25_status': 'ready', 'provider': 'bailian', 'reason': 'embedding_storage_unavailable'}


def dense_candidates(query,target,documents,rows,client=None):
    state,_,_,_=load_snapshot(target)
    cfg=configuration(target)
    # The same scope that admitted the documents governs the vector route: in a
    # library batch every enabled document may contribute, not a fixed allowlist.
    permitted_ids=allowed_document_ids(target,documents,cfg=cfg)
    permitted={ident:doc for ident,doc in documents.items() if ident in permitted_ids}
    eligible=[row for row in rows if row['document_id'] in permitted]
    scores,meta=semantic_scores(query,target,eligible,state['checksum'],client or client_for(target))
    found={}
    for row in eligible:
        if row['id'] not in scores:continue
        score=scores[row['id']];ident=row['document_id']
        if ident not in found or score>found[ident]['score']:
            found[ident]={'score':score,'base':row}
    return found,dict(meta,embedding_model=cfg['embedding']['model'],dimensions=cfg['embedding']['dimensions'],
                      provider='bailian',ranking='pgvector_cosine',dense_candidates=len(scores),dense_documents=len(found),
                      material_scope=material_scope(cfg),scope_documents=len(permitted),library_documents=len(documents))
