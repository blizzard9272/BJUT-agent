"""Explicit per-batch cloud retrieval authorization, independent of model-only trials."""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
from pathlib import Path

from integrations.embedding_client import EmbeddingError, EmbeddingSettings
from integrations.llm_client import ModelError

capability = ContextVar('approved_embedding_send', default=None)
document_build = ContextVar('verified_document_build', default=None)
retry_authorization = ContextVar('operator_approved_embedding_retry', default=None)


@contextmanager
def approved_retry_scope(target, payload_hash, approval_ref):
    """One explicit operator approval creates one new attempt, retaining the old one."""
    cfg = require_authorization(target)
    from persistence.postgres_store import engine_for
    with engine_for(str(Path(target).resolve())).connect() as c:
        receipt = c.exec_driver_sql("SELECT details_json FROM cloud_operator_audit WHERE action='embedding_retry_approved' AND approval_ref=%s AND batch_id=%s ORDER BY id DESC LIMIT 1",
                                  (approval_ref, cfg['batch_id'])).scalar()
        old = c.exec_driver_sql('SELECT r.status FROM cloud_embedding_attempts a JOIN rag_requests r ON r.request_id=a.ledger_id WHERE a.payload_hash=%s',
                              (payload_hash,)).scalar()
    if not receipt or old != 'uncertain' or json.loads(receipt).get('payload_hash') != payload_hash:
        raise EmbeddingError('embedding_retry_approval_required')
    token = retry_authorization.set({'target': str(Path(target).resolve()), 'payload_hash': payload_hash,
                                    'policy_hash': authorization_hash(cfg), 'approval_ref': approval_ref})
    try:
        yield
    finally:
        retry_authorization.reset(token)


def authorized_attempt_hash(target, cfg, payload_hash):
    retry = retry_authorization.get()
    if retry is None:
        return payload_hash
    if (retry['target'] != str(Path(target).resolve()) or retry['policy_hash'] != authorization_hash(cfg)
            or retry['payload_hash'] != payload_hash):
        raise EmbeddingError('embedding_retry_approval_required')
    return sha256(json.dumps(['explicit-approved-retry-v1', payload_hash, retry['approval_ref']], separators=(',', ':')).encode()).hexdigest()


@contextmanager
def document_build_scope(target, checksum, settings):
    """Verify a full source once; recheck each batch's versions before sending."""
    from retrieval.search import load_snapshot
    from retrieval.vector_cache import chunk_text
    from security.cloud_scope import allowed_document_ids
    cfg = require_authorization(target)
    state, docs, rows, _ = load_snapshot(target, validate_scope=True)
    if state['checksum'] != checksum:
        raise EmbeddingError('embedding_source_changed')
    allowed = allowed_document_ids(target, docs, cfg=cfg)
    inputs = {}
    for row in rows:
        if row['document_id'] in allowed:
            inputs.setdefault(chunk_text(row, docs[row['document_id']]), set()).add(row['document_id'])
    token = document_build.set({'target': str(Path(target).resolve()), 'policy_hash': authorization_hash(cfg),
        'checksum': checksum, 'documents': docs, 'inputs': inputs, 'namespace': settings.namespace()})
    try:
        yield
    finally:
        document_build.reset(token)


def validate_build_batch(target, texts, settings, cfg, build):
    from contextlib import closing
    from persistence.storage import connect
    from retrieval.search import source_fingerprint
    from security.cloud_scope import document_allowed
    from security.credential_payload import check
    if (build['target'] != str(Path(target).resolve()) or build['policy_hash'] != authorization_hash(cfg)
            or build['namespace'] != settings.namespace() or not cfg['purposes']['document']
            or not texts or any(text not in build['inputs'] for text in texts)):
        raise EmbeddingError('embedding_material_denied')
    check(texts, secret=settings.api_key)
    import os
    home = os.environ.get('BJUT_RUNTIME_ROOT')
    if home:
        try:
            collector_token = (Path(home) / 'private/collector.token').read_text('ascii').strip()
        except (OSError, UnicodeError):
            collector_token = ''
        if collector_token:
            check(texts, secret=collector_token)
    ids = sorted({did for text in texts for did in build['inputs'][text]})
    with closing(connect(target)) as connection:
        state = connection.execute('SELECT status,checksum FROM retrieval_state WHERE id=1').fetchone()
        if not state or state['status'] != 'ready' or state['checksum'] != build['checksum']:
            raise EmbeddingError('embedding_source_changed')
        placeholders = ','.join('?' for _ in ids)
        docs = {row['id']: dict(row) for row in connection.execute(f'SELECT * FROM documents WHERE id IN ({placeholders})', ids)}
    if set(docs) != set(ids):
        raise EmbeddingError('embedding_source_changed')
    for did, doc in docs.items():
        before = build['documents'][did]
        if (doc['content_fingerprint'] != before['content_fingerprint'] or not document_allowed(target, doc, cfg=cfg)
                or source_fingerprint(doc, target) != before['content_fingerprint']):
            raise EmbeddingError('embedding_source_changed')
    return cfg


def managed(cfg):
    """Version 2 and 3 batches share purposes, epoch and budget enforcement."""
    from security.cloud_scope import managed as is_managed
    return is_managed(cfg)


def configuration(target):
    from security.cloud_scope import configuration as cloud_configuration
    cloud=cloud_configuration(target)
    return cloud if cloud and cloud.get('embedding') else None


def authorization_hash(cfg):
    names=('batch_id','space_id','nonce','documents','queries','embedding','model','base_url','region',
           'max_calls','batch_limits','input_yuan_per_million','output_yuan_per_million')
    if cfg.get('version')==3:
        names+=('version','target','data_class','policy_revision','purposes','material_scope')
        if cfg.get('deployment') is not None:names+=('deployment',)
    elif cfg.get('version')==2:
        names+=('version','target','data_class','policy_revision','purposes')
        if cfg.get('deployment') is not None:names+=('deployment',)
    if 'budget_mode' in cfg:names+=('budget_mode',)
    if 'ocr' in cfg:names+=('ocr',)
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
    from security.cloud_scope import material_scope, settings as model_settings
    from retrieval.vector_cache import digest
    cfg=configuration(target)
    if not cfg:raise EmbeddingError('embedding_config_invalid')
    emb=cfg['embedding']
    if emb.get('provider')!='bailian':raise EmbeddingError('embedding_config_invalid')
    if material_scope(cfg)=='library':
        # Library-wide vectors get their own stable namespace. The previous
        # named-batch namespace is left untouched so its vectors remain valid
        # for rollback and audit instead of being rebuilt by an unbudgeted run.
        source_scope=digest({'material_scope':'library','space_id':cfg['space_id']})
    else:
        source_scope=digest(cfg['documents'])
    from integrations.embedding_client import dense_provider
    local=EmbeddingSettings.load()
    if dense_provider()=='bailian':
        local.validate()
        if any(getattr(local,key)!=emb[key] for key in ('model','dimensions','region','base_url')):
            raise EmbeddingError('embedding_scope_mismatch')
    value=EmbeddingSettings(api_key=local.api_key or model_settings(target).api_key,enabled=True,
        model=emb['model'],dimensions=emb['dimensions'],region=emb['region'],base_url=emb['base_url'],
        min_similarity=emb.get('min_similarity',.55),space_id=cfg['space_id'],source_scope=source_scope)
    value.validate()
    if value.dimensions!=1024:raise EmbeddingError('embedding_config_invalid')
    return value


def client_for(target, transport=None):
    from integrations.embedding_client import EmbeddingClient
    return EmbeddingClient(settings_for(target),transport=transport,target=target)


def validate_payload(target,texts,kind,settings):
    from security.cloud_scope import allowed_document_ids, managed, validate_payload as check_materials
    from retrieval.search import load_snapshot
    from retrieval.vector_cache import chunk_text
    try:
        cfg=require_authorization(target)
        build = document_build.get()
        if kind == 'document' and build is not None:
            if settings.namespace() != settings_for(target).namespace():
                raise EmbeddingError('embedding_scope_mismatch')
            return validate_build_batch(target, texts, settings, cfg, build)
        check_materials(target,texts)
    except ModelError as error:
        raise EmbeddingError(error.code) from None
    if settings.namespace()!=settings_for(target).namespace():raise EmbeddingError('embedding_scope_mismatch')
    if managed(cfg) and (kind not in ('document','query') or not cfg['purposes'][kind]):
        raise EmbeddingError('embedding_material_denied')
    if kind=='document':
        _,documents,rows,_=load_snapshot(target)
        allowed_ids=allowed_document_ids(target,documents,cfg=cfg)
        allowed={chunk_text(row,documents[row['document_id']]) for row in rows
                 if row['document_id'] in allowed_ids}
    elif kind=='query' and managed(cfg):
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
        payload_hash = authorized_attempt_hash(target, cfg, payload_hash)
        grant={'target':str(Path(target).resolve()),'nonce':cfg['nonce'],'kind':'embedding_'+kind,
               'endpoint':settings.base_url+'/services/embeddings/text-embedding/text-embedding',
               'payload_hash':payload_hash}
        if managed(cfg):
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
    if managed(cfg):
        from persistence.postgres_store import engine_for
        with engine_for(str(Path(target).resolve())).connect() as c:
            epoch=c.exec_driver_sql('SELECT authorization_epoch FROM cloud_batch_authorizations WHERE batch_id=%s',(cfg['batch_id'],)).scalar_one()
        if grant.get('epoch')!=epoch:return False
    return grant['nonce']==cfg['nonce']


def enforce_budget(c,target,cfg,provider,model,payload_bytes,units,cost):
    """Called in the existing reservation transaction; locks serialize all batch limits."""
    from decimal import Decimal
    columns='policy_hash,approved,authorization_epoch' if managed(cfg) else 'policy_hash,approved'
    row=c.execute('SELECT '+columns+' FROM cloud_batch_authorizations WHERE batch_id=? FOR UPDATE',
                  (cfg['batch_id'],)).fetchone()
    if not row or not row['approved'] or row['policy_hash']!=authorization_hash(cfg):
        raise ModelError('cloud_batch_authorization_required')
    if managed(cfg):
        if provider=='embedding':
            current=capability.get();epoch=current.get('epoch') if current else None
        else:
            from security.cloud_scope import capability as model_capability
            current=model_capability.get();epoch=current[2] if current and len(current)>2 else None
        if epoch!=row['authorization_epoch']:raise ModelError('cloud_batch_authorization_required')
    limits=cfg['batch_limits']
    rows=[dict(r) for r in c.execute('SELECT provider,status,actual_cost,reserved_cost,units,payload_bytes FROM rag_requests')]
    exposure=sum((Decimal(r['actual_cost'] if r['status']=='settled' else r['reserved_cost']) for r in rows),Decimal(0))
    if limits['max_cost_yuan'] is not None and exposure+cost>Decimal(limits['max_cost_yuan']):raise EmbeddingError('cloud_batch_budget_exhausted')
    if provider=='embedding':
        embedded=[r for r in rows if r['provider']=='embedding']
        if (model!=cfg['embedding']['model']
            or (limits['max_embedding_requests'] is not None and len(embedded)>=limits['max_embedding_requests'])
            or (limits['max_embedding_items'] is not None and sum(r['units'] for r in embedded)+units>limits['max_embedding_items'])
            or (limits['max_embedding_token_upper_bound'] is not None and sum(r['payload_bytes'] for r in embedded)+payload_bytes>limits['max_embedding_token_upper_bound'])):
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
