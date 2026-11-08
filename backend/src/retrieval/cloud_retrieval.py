"""Cloud dense evidence for the existing parent-reading/RRF retrieval pipeline."""
from security.cloud_embedding import client_for, configuration
from security.cloud_scope import document_allowed
from retrieval.search import load_snapshot
from retrieval.vector_cache import sync_index, semantic_scores


def enabled(target):
    cfg=configuration(target)
    return bool(cfg and cfg.get('retrieval_mode','hybrid')=='hybrid')


def prepare_index(target,client=None,*,max_batches=None):
    state,documents,rows,_=load_snapshot(target)
    return sync_index(target,rows,documents,state['checksum'],client or client_for(target),max_batches=max_batches)


def dense_candidates(query,target,documents,rows,client=None):
    state,_,_,_=load_snapshot(target)
    cfg=configuration(target)
    permitted={ident:doc for ident,doc in documents.items()
               if str(ident) in cfg['documents'] and document_allowed(target,doc)}
    eligible=[row for row in rows if row['document_id'] in permitted]
    scores,meta=semantic_scores(query,target,eligible,state['checksum'],client or client_for(target))
    found={}
    for row in eligible:
        if row['id'] not in scores:continue
        score=scores[row['id']];ident=row['document_id']
        if ident not in found or score>found[ident]['score']:
            found[ident]={'score':score,'base':row}
    cfg=configuration(target)
    return found,dict(meta,embedding_model=cfg['embedding']['model'],dimensions=cfg['embedding']['dimensions'],
                      provider='bailian',ranking='pgvector_cosine',dense_candidates=len(scores),dense_documents=len(found))
