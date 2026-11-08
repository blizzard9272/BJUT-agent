"""Explicit per-batch cloud retrieval authorization, independent of model-only trials."""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
from pathlib import Path

from integrations.embedding_client import EmbeddingError, EmbeddingSettings
from integrations.llm_client import ModelError

capability = ContextVar('approved_embedding_send', default=None)


def configuration(target):
    from security.cloud_scope import configuration as cloud_configuration
    cloud=cloud_configuration(target)
    return cloud if cloud and cloud.get('embedding') else None


def authorization_hash(cfg):
    names=('batch_id','space_id','nonce','documents','queries','embedding','model','base_url','region',
           'max_calls','batch_limits','input_yuan_per_million','output_yuan_per_million')
    if cfg.get('version')==2:
        names+=('version','target','data_class','policy_revision','purposes')
        if cfg.get('deployment') is not None:names+=('deployment',)
    return sha256(json.dumps({k:cfg.get(k) for k in names},ensure_ascii=False,sort_keys=True,
                             separators=(',',':')).encode()).hexdigest()


def require_authorization(target):
    cfg=configuration(target)
    if not cfg:raise ModelError('cloud_batch_authorization_required')
    from persistence.postgres_store import engine_for
    with engine_for(str(Path(target).resolve())).connect() as c:
        row=c.exec_driver_sql('SELECT policy_hash,approved FROM cloud_batch_authorizations WHERE batch_id=%s',
                             (cfg['batch_id'],)).first()
    if not row or not row[1] or row[0]!=authorization_hash(cfg):
        raise ModelError('cloud_batch_authorization_required')
    return cfg


def settings_for(target):
    from security.cloud_scope import settings as model_settings
    from retrieval.vector_cache import digest
    cfg=configuration(target)
    if not cfg:raise EmbeddingError('embedding_config_invalid')
    emb=cfg['embedding']
    if emb.get('provider')!='bailian':raise EmbeddingError('embedding_config_invalid')
    value=EmbeddingSettings(api_key=model_settings(target).api_key,enabled=True,
        model=emb['model'],dimensions=emb['dimensions'],region=emb['region'],base_url=emb['base_url'],
        min_similarity=emb.get('min_similarity',.55),space_id=cfg['space_id'],source_scope=digest(cfg['documents']))
    value.validate()
    if value.dimensions!=1024:raise EmbeddingError('embedding_config_invalid')
    return value


def client_for(target, transport=None):
    from integrations.embedding_client import EmbeddingClient
    return EmbeddingClient(settings_for(target),transport=transport,target=target)


def validate_payload(target,texts,kind,settings):
    from security.cloud_scope import validate_payload as check_materials
    from security.cloud_scope import document_allowed
    from retrieval.search import load_snapshot
    from retrieval.vector_cache import chunk_text
    try:
        cfg=require_authorization(target)
        check_materials(target,texts)
    except ModelError as error:
        raise EmbeddingError(error.code) from None
    if settings.namespace()!=settings_for(target).namespace():raise EmbeddingError('embedding_scope_mismatch')
    if cfg.get('version')==2 and (kind not in ('document','query') or not cfg['purposes'][kind]):
        raise EmbeddingError('embedding_material_denied')
    if kind=='document':
        _,documents,rows,_=load_snapshot(target)
        allowed={chunk_text(row,documents[row['document_id']]) for row in rows
                 if document_allowed(target,documents[row['document_id']])}
    elif kind=='query' and cfg.get('version')==2:
        if not texts or any(not isinstance(t,str) or not t.strip() or len(t.encode('utf-8'))>8000 for t in texts):
            raise EmbeddingError('embedding_input_limit')
        return cfg
    elif kind=='query':allowed=set(cfg['queries'])
    else:raise EmbeddingError('embedding_input_limit')
    if not texts or any(not isinstance(t,str) or t not in allowed for t in texts):
        raise EmbeddingError('embedding_material_denied')
    return cfg


@contextmanager
def approved_send(target,texts,kind,settings):
    from security.data_domains import space_context
    with space_context(target):
        cfg=validate_payload(target,texts,kind,settings)
        payload_hash=sha256(json.dumps([settings.namespace(),kind,texts],ensure_ascii=False,
                                      separators=(',',':')).encode()).hexdigest()
        grant={'target':str(Path(target).resolve()),'nonce':cfg['nonce'],'kind':'embedding_'+kind,
               'endpoint':settings.base_url+'/services/embeddings/text-embedding/text-embedding',
               'payload_hash':payload_hash}
        if cfg.get('version')==2:
            from persistence.postgres_store import engine_for
            with engine_for(str(Path(target).resolve())).connect() as c:
                grant['epoch']=c.exec_driver_sql('SELECT authorization_epoch FROM cloud_batch_authorizations WHERE batch_id=%s',(cfg['batch_id'],)).scalar_one()
        token=capability.set(grant)
        try:yield
        finally:capability.reset(token)


def permits(target,kind):
    grant=capability.get()
    if not (grant and grant['target']==str(Path(target).resolve()) and grant['kind']==kind):return False
    cfg=require_authorization(target)  # Recheck revocation immediately before transmission.
    if cfg.get('version')==2:
        from persistence.postgres_store import engine_for
        with engine_for(str(Path(target).resolve())).connect() as c:
            epoch=c.exec_driver_sql('SELECT authorization_epoch FROM cloud_batch_authorizations WHERE batch_id=%s',(cfg['batch_id'],)).scalar_one()
        if grant.get('epoch')!=epoch:return False
    return grant['nonce']==cfg['nonce']


def enforce_budget(c,target,cfg,provider,model,payload_bytes,units,cost):
    """Called in the existing reservation transaction; locks serialize all batch limits."""
    from decimal import Decimal
    columns='policy_hash,approved,authorization_epoch' if cfg.get('version')==2 else 'policy_hash,approved'
    row=c.execute('SELECT '+columns+' FROM cloud_batch_authorizations WHERE batch_id=? FOR UPDATE',
                  (cfg['batch_id'],)).fetchone()
    if not row or not row['approved'] or row['policy_hash']!=authorization_hash(cfg):
        raise ModelError('cloud_batch_authorization_required')
    if cfg.get('version')==2:
        if provider=='embedding':
            current=capability.get();epoch=current.get('epoch') if current else None
        else:
            from security.cloud_scope import capability as model_capability
            current=model_capability.get();epoch=current[2] if current and len(current)>2 else None
        if epoch!=row['authorization_epoch']:raise ModelError('cloud_batch_authorization_required')
    limits=cfg['batch_limits']
    rows=[dict(r) for r in c.execute('SELECT provider,status,actual_cost,reserved_cost,units,payload_bytes FROM rag_requests')]
    exposure=sum((Decimal(r['actual_cost'] if r['status']=='settled' else r['reserved_cost']) for r in rows),Decimal(0))
    if exposure+cost>Decimal(limits['max_cost_yuan']):raise EmbeddingError('cloud_batch_budget_exhausted')
    if provider=='embedding':
        embedded=[r for r in rows if r['provider']=='embedding']
        if (model!=cfg['embedding']['model'] or len(embedded)>=limits['max_embedding_requests']
            or sum(r['units'] for r in embedded)+units>limits['max_embedding_items']
            or sum(r['payload_bytes'] for r in embedded)+payload_bytes>limits['max_embedding_token_upper_bound']):
            raise EmbeddingError('cloud_batch_budget_exhausted')
        grant=capability.get()
        if not grant or grant['target']!=str(Path(target).resolve()):raise EmbeddingError('embedding_scope_missing')
        if c.execute('SELECT 1 FROM cloud_embedding_attempts WHERE payload_hash=?',(grant['payload_hash'],)).fetchone():
            raise EmbeddingError('embedding_uncertain')
    elif provider!='model' or model!=cfg['model']:
        raise EmbeddingError('cloud_batch_budget_exhausted')


def bind_reservation(c,ledger_id):
    grant=capability.get()
    if grant:
        c.execute('INSERT INTO cloud_embedding_attempts(payload_hash,ledger_id) VALUES(?,?)',
                  (grant['payload_hash'],ledger_id))
