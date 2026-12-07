"""Version-bound local consent and narrow model-only egress capability.

This does not change the data-domain egress flag or grant search/embedding access.
Policy is local administration, never supplied by an HTTP request.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
from integrations.llm_client import ModelError, Settings
from sqlalchemy.exc import SQLAlchemyError

capability = ContextVar('approved_cloud_send', default=None)

NAMED_SCOPE = 'named'
LIBRARY_SCOPE = 'library'
MATERIAL_SCOPES = (NAMED_SCOPE, LIBRARY_SCOPE)


def account_balance_budget(cfg):
    """Only explicitly administered daily-library policies may omit batch caps."""
    return bool(cfg and cfg.get('budget_mode') == 'account_balance' and cfg.get('version') == 3
                and cfg.get('deployment') == 'managed_local' and cfg.get('material_scope') == LIBRARY_SCOPE)


def valid_model_limit(cfg):
    limit = cfg.get('max_calls')
    return (limit is None and account_balance_budget(cfg)) or (type(limit) is int and 1 <= limit <= (30 if cfg.get('version') == 1 else 300))


def managed(cfg):
    """Version 3 keeps every Version 2 batch control and widens only the material scope."""
    return bool(cfg and cfg.get('version') in (2, 3))


def material_scope(cfg):
    """Named policies keep the per-document allowlist; library policies use the whole library."""
    return (cfg or {}).get('material_scope') or NAMED_SCOPE


def validate_policy_shape(value,target,*,managed=False):
    """Validate local administration input without creating authorization or traffic."""
    from decimal import Decimal
    version=value.get('version')
    scope=value.get('material_scope',NAMED_SCOPE)
    documents=value.get('documents')
    if (version not in (2,3) or scope not in MATERIAL_SCOPES or (version==2 and scope!=NAMED_SCOPE)
        or value.get('deployment')!='managed_local'
        or Path(value['target']).resolve()!=Path(target).resolve() or not isinstance(documents,dict)
        or (version==3 and scope!=LIBRARY_SCOPE and not documents)
        or any(not str(i).isdigit() or not isinstance(h,str) or len(h)!=64 for i,h in documents.items())
        or not valid_model_limit(value) or value.get('data_class')!='explicit_authorized'
        or any(not isinstance(value.get(k),str) or not value[k] for k in ('batch_id','space_id','nonce'))
        or type(value.get('policy_revision')) is not int or value['policy_revision']<1):
        raise ValueError('managed_policy_invalid')
    purposes=value['purposes']
    if not isinstance(purposes,dict) or set(purposes)!={'document','query','context','history'} or any(type(v) is not bool for v in purposes.values()):raise ValueError('managed_purposes_invalid')
    limits=value['batch_limits']
    if value.get('budget_mode', 'bounded') not in ('bounded', 'account_balance'):
        raise ValueError('managed_budget_invalid')
    if value.get('budget_mode') == 'account_balance' and not account_balance_budget(value):
        raise ValueError('managed_budget_invalid')
    for key in ('max_embedding_requests','max_embedding_items','max_embedding_token_upper_bound'):
        if limits[key] is None and account_balance_budget(value):continue
        if type(limits[key]) is not int or not 0<=limits[key]<=10_000_000:raise ValueError('managed_budget_invalid')
    if limits['max_cost_yuan'] is not None or not account_balance_budget(value):
        cost=Decimal(limits['max_cost_yuan'])
        if not cost.is_finite() or not 0<=cost<=1000:raise ValueError('managed_budget_invalid')
    if value['model'] not in {'deepseek-v4-pro-0813','deepseek-v4.1-flash'}:
        raise ValueError('managed_model_mismatch')
    for key,minimum in [('input_yuan_per_million',9),('output_yuan_per_million',27)]:
        price=Decimal(value[key])
        if not price.is_finite() or price<minimum:raise ValueError('managed_price_invalid')
    Settings('local-shape-check',value['model'],value['base_url'],value['region']).validate()
    emb=value['embedding']
    from integrations.embedding_client import EmbeddingSettings
    if emb['provider']!='bailian' or emb['dimensions']!=1024:raise ValueError('managed_embedding_invalid')
    EmbeddingSettings(api_key='local-shape-check',enabled=True,model=emb['model'],dimensions=emb['dimensions'],
        region=emb['region'],base_url=emb['base_url'],min_similarity=emb.get('min_similarity',.55)).validate()
    if value.get('ocr') is not None:
        from integrations.cloud_ocr import validate_ocr_policy
        validate_ocr_policy(value['ocr'])


def configuration(target):
    filename = os.environ.get('BJUT_CLOUD_POLICY_FILE')
    if not filename:
        return None
    try:
        value = json.loads(Path(filename).read_text('utf-8'))
        version=value['version']
        scope=value.get('material_scope',NAMED_SCOPE)
        if (version not in (1, 2, 3) or Path(value['target']).resolve() != Path(target).resolve()
                or value['data_class'] != ('public_synthetic_only' if version==1 else 'explicit_authorized')
                or scope not in MATERIAL_SCOPES or (version<3 and scope!=NAMED_SCOPE)
                or not isinstance(value['documents'],dict)
                or (not value['documents'] and (version==1 or (version==3 and scope==NAMED_SCOPE)))
                or not valid_model_limit(value)
                or not 5 <= value.get('request_timeout_seconds',30) <= 120):
            raise ValueError()
        if version in (2,3):
            # Legacy policies retain their synthetic boundary. Managed policies
            # require a migrated database and explicit local registration below.
            project_root=Path(os.environ.get('BJUT_VERSION_FILE',str(Path(__file__).resolve().parents[3]/'VERSION'))).resolve().parent
            if not (project_root/'scripts/project.ps1').is_file():raise ValueError()
            trial_root=project_root/'var'/'trials'
            if value.get('deployment')=='managed_local':
                validate_policy_shape(value,target,managed=True)
            elif (version!=2 or value.get('deployment') is not None or os.environ.get('BJUT_EXPERIMENTAL_CLOUD_DAILY')!='synthetic_only'
                  or not Path(target).resolve().is_relative_to(trial_root.resolve())):raise ValueError()
            purposes=value.get('purposes')
            if not isinstance(purposes,dict) or set(purposes)!={'document','query','context','history'} or any(type(v) is not bool for v in purposes.values()):
                raise ValueError()
        from security.data_domains import policy
        domain = policy(target)
        if (not domain or domain['space_id'] != value['space_id']
                or domain['external_allowed'] or domain['revision'] != value['policy_revision']):
            raise ValueError()
        from persistence.postgres_store import engine_for
        with engine_for(str(Path(target).resolve())).connect() as c:
            marker = c.exec_driver_sql('SELECT nonce FROM p34_cloud_target WHERE singleton=1').scalar_one()
            if value.get('deployment')=='managed_local':
                if c.exec_driver_sql('SELECT version_num FROM cloud_alembic_version').scalar_one()!='cloud_0001':raise ValueError()
                registration=c.exec_driver_sql('SELECT target_path,space_id,nonce,policy_path FROM cloud_deployment_registration WHERE singleton=1').first()
                expected=(str(Path(target).resolve()),value['space_id'],value['nonce'],str(Path(filename).resolve()))
                if not registration or tuple(registration)!=expected:raise ValueError()
        if marker != value['nonce']:
            raise ValueError()
        return value
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, SQLAlchemyError):
        raise ModelError('cloud_scope_denied') from None


def settings(target):
    cfg = configuration(target)
    from dotenv import dotenv_values
    filename = os.environ.get('BJUT_ENV_FILE')
    if not filename or not Path(filename).is_file():
        raise ModelError('model_not_configured')
    local = dotenv_values(filename, encoding='utf-8-sig', interpolate=False)
    if not all(local.get(k) for k in ('BJUT_MODEL','BJUT_MODEL_BASE_URL','BJUT_MODEL_REGION')):
        raise ModelError('cloud_config_mismatch')
    source = cfg.get('credential_source', 'local_file') if cfg else None
    if source not in {'local_file', 'process_environment'}:
        raise ModelError('cloud_config_mismatch')
    key = os.environ.get('DASHSCOPE_API_KEY','') if source == 'process_environment' else local.get('DASHSCOPE_API_KEY','')
    value = Settings((key or '').strip(),local['BJUT_MODEL'].strip(),local['BJUT_MODEL_BASE_URL'].strip(),local['BJUT_MODEL_REGION'].strip())
    value.validate()
    if not cfg or any(cfg[key] != getattr(value, key) for key in ('model', 'base_url', 'region')):
        raise ModelError('cloud_config_mismatch')
    return value


def document_allowed(target, document, *, cfg=None):
    """One document's eligibility under the configured material scope.

    A named policy additionally binds the document's exact content fingerprint.
    A library policy admits every enabled document of this space; version and
    fingerprint binding then happens per evidence item when it is read.
    """
    cfg = configuration(target) if cfg is None else cfg
    if not cfg or not document.get('enabled'):
        return False
    if (document.get('space_id') or cfg['space_id']) != cfg['space_id']:
        return False
    if material_scope(cfg) != LIBRARY_SCOPE and cfg['documents'].get(str(document['id'])) != document.get('content_fingerprint'):
        return False
    if managed(cfg):
        from persistence.asset_store import validate_child
        try:
            validate_child(target, document['id'])
        except (ValueError, OSError):
            return False
    return True


def allowed_document_ids(target, documents=None, *, cfg=None, verify_originals=True):
    """Resolve the whole cloud-visible document set with a single policy load."""
    cfg = configuration(target) if cfg is None else cfg
    if not cfg:
        return set()
    if documents is None:
        from persistence.storage import list_document_scope
        documents = {row['id']: row for row in list_document_scope(target)}
    if material_scope(cfg) != LIBRARY_SCOPE:
        return {ident for ident, document in documents.items()
                if document_allowed(target, document, cfg=cfg)}
    from persistence.asset_store import validated_child_ids
    children, valid_children = (validated_child_ids(target, documents) if verify_originals else
                               validated_child_ids(target, documents, verify_originals=False))
    allowed = set()
    for ident, document in documents.items():
        if not document.get('enabled'):
            continue
        if (document.get('space_id') or cfg['space_id']) != cfg['space_id']:
            continue
        if ident in children and ident not in valid_children:
            continue
        allowed.add(ident)
    return allowed


# Codes raised strictly before any provider request is built. A turn that ended
# with one of them never left the machine, so it is an audit record rather than
# history. Anything else (provider error, timeout, exhausted retry, unknown code)
# may have been sent and stays on the conservative path.
PRE_SEND_REFUSALS = frozenset({
    'cloud_scope_denied',
    'cloud_material_denied',
    'cloud_batch_authorization_required',
    'cloud_batch_budget_exhausted',
    'cloud_history_denied',
    'cloud_history_disabled',
    'cloud_config_mismatch',
})


def pre_send_refusal(value):
    """True only for a finished turn whose own receipt proves nothing was sent.

    Conservative by construction: an unfinished turn, a missing or corrupt
    receipt, a turn that called the model, produced an answer or carried sources
    never qualifies. `insufficient` is a normal answer about coverage, not a
    refusal, so history keeps it as a topic.
    """
    if not isinstance(value, dict):
        return False
    if value.get('status') != 'error':
        return False
    if value.get('error_code') not in PRE_SEND_REFUSALS:
        return False
    if value.get('model_called') or value.get('answer'):
        return False
    return not (value.get('sources') or value.get('paragraphs'))


def _refused_before_send(c, request_ids):
    """Turns the scope gate refused before any provider call are audit records.

    A denied question (`cloud_material_denied`) has no cloud grant and no answer,
    exactly like imported pre-cloud lineage. It must stay visible in the thread,
    but treating it as history would block every later question forever even
    though nothing ever left the machine. Only a *finished* turn whose receipt is
    intact and proves no provider call, no local call, no answer and no source
    qualifies. Unfinished, unreadable or unverifiable turns keep the historical
    refusal.
    """
    if not request_ids:
        return set()
    probe=c.exec_driver_sql("SELECT to_regclass('public.p2_attempts') AS t").first()
    if not probe or not probe[0]:
        # Without the attempt ledger a send cannot be ruled out: stay conservative.
        return set()
    rows=c.exec_driver_sql('''SELECT r.request_id, r.status, r.result_json,
        (SELECT count(*) FROM p2_attempts a WHERE a.request_id=r.request_id) AS attempts
        FROM p2_requests r WHERE r.request_id = ANY(%s)''',(list(request_ids),)).all()
    local=c.exec_driver_sql("SELECT to_regclass('public.p32_local_calls') AS t").first()
    local=bool(local and local[0])
    refused=set()
    for request_id,status,result,attempts in rows:
        if status!='done' or attempts:
            continue
        try: value=json.loads(result) if result else None
        except (TypeError,ValueError): value=None
        if not pre_send_refusal(value):
            continue
        if local and c.exec_driver_sql('SELECT count(*) FROM p32_local_calls WHERE request_id=%s',
                                       (request_id,)).scalar_one():
            continue
        refused.add(request_id)
    return refused


def check_request(target, request_id):
    """Reject imported/pre-cloud lineage, adopting older grants of the same space.

    A daily library batch replaces the previous batch's authorization summary.
    Conversations that were already legitimately in the cloud channel therefore
    keep working: their older grants are re-bound to the current policy and
    epoch instead of failing the whole thread. Turns refused before any send stay
    as audit records and do not block the thread; everything else that was never
    granted in any cloud batch remains refused.
    """
    cfg = configuration(target)
    if not cfg:
        return {}
    if managed(cfg):
        from security.cloud_embedding import require_authorization, authorization_hash
        require_authorization(target)
        if not cfg['purposes']['query'] or not cfg['purposes']['context']:
            raise ModelError('cloud_scope_denied')
        fingerprint=authorization_hash(cfg)
        from persistence.postgres_store import engine_for
        with engine_for(str(Path(target).resolve())).begin() as c:
            auth=c.exec_driver_sql('SELECT policy_hash,approved,authorization_epoch FROM cloud_batch_authorizations WHERE batch_id=%s FOR UPDATE',(cfg['batch_id'],)).first()
            if not auth or not auth[1] or auth[0]!=fingerprint:
                raise ModelError('cloud_batch_authorization_required')
            epoch=auth[2]
            row=c.exec_driver_sql('SELECT thread_id FROM p2_requests WHERE request_id=%s',(request_id,)).first()
            if not row:raise ModelError('cloud_scope_denied')
            previous=c.exec_driver_sql('''SELECT r.request_id, g.policy_hash, g.authorization_epoch FROM p2_requests r
                LEFT JOIN cloud_request_grants g ON g.request_id=r.request_id
                WHERE r.thread_id=%s AND r.request_id<>%s''',(row[0],request_id)).all()
            ungranted=[r[0] for r in previous if r[1] is None or r[2] is None]
            refused=_refused_before_send(c,ungranted) if ungranted else set()
            if len(refused)!=len(ungranted):
                raise ModelError('cloud_history_denied')
            # A refused turn keeps no grant: re-binding it would turn an audit record
            # into authorizable history.
            stale=[r[0] for r in previous if r[1] is not None and r[2] is not None
                   and r[0] not in refused and (r[1]!=fingerprint or r[2]!=epoch)]
            if stale and not cfg['purposes']['history']:
                raise ModelError('cloud_history_disabled')
            if stale:
                c.exec_driver_sql('UPDATE cloud_request_grants SET policy_hash=%s,authorization_epoch=%s WHERE request_id=ANY(%s)',
                                  (fingerprint,epoch,stale))
            existing=c.exec_driver_sql('SELECT policy_hash,authorization_epoch FROM cloud_request_grants WHERE request_id=%s',(request_id,)).first()
            if existing and (existing[0]!=fingerprint or existing[1]!=epoch):
                # A retried request keeps its original grant; re-bind it to this batch.
                c.exec_driver_sql('UPDATE cloud_request_grants SET policy_hash=%s,authorization_epoch=%s WHERE request_id=%s',
                                  (fingerprint,epoch,request_id))
                stale=stale+[request_id]
            c.exec_driver_sql('INSERT INTO cloud_request_grants(request_id,policy_hash,authorization_epoch) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',(request_id,fingerprint,epoch))
        return {'history_adopted': len(stale), 'history_refused': len(refused)}
    from persistence.postgres_store import engine_for
    with engine_for(str(Path(target).resolve())).begin() as c:
        row = c.exec_driver_sql('SELECT thread_id FROM p2_requests WHERE request_id=%s', (request_id,)).first()
        if not row:
            raise ModelError('cloud_scope_denied')
        unsafe = c.exec_driver_sql('''SELECT count(*) FROM p2_requests r WHERE thread_id=%s
            AND request_id<>%s AND NOT EXISTS(SELECT 1 FROM p34_cloud_requests a WHERE a.request_id=r.request_id)''',
            (row[0], request_id)).scalar_one()
        if unsafe:
            raise ModelError('cloud_history_denied')
        c.exec_driver_sql('INSERT INTO p34_cloud_requests(request_id) VALUES(%s) ON CONFLICT DO NOTHING', (request_id,))
    return {}


def validate_payload(target, messages):
    """Defense in depth against disallowed source text in query/context/tool output."""
    cfg = configuration(target)
    if managed(cfg):
        from security.cloud_embedding import require_authorization
        require_authorization(target)
    from persistence.storage import get_document, list_document_bodies, list_document_scope
    # Inspect actual string values as well as their wire representation. JSON
    # escapes line breaks and nested message JSON; comparing only the serialized
    # form misses a verbatim forbidden source carried in those values.
    strings=[]
    def collect(value,depth=0):
        if depth>24:raise ModelError('cloud_material_denied')
        if isinstance(value,dict):
            for key,item in value.items():collect(str(key),depth+1);collect(item,depth+1)
        elif isinstance(value,(list,tuple)):
            for item in value:collect(item,depth+1)
        elif isinstance(value,str):
            strings.append(value)
            if value.lstrip().startswith(('{','[','"')):
                try:decoded=json.loads(value)
                except (ValueError,TypeError):return
                if decoded!=value:collect(decoded,depth+1)
    collect(messages)
    text = json.dumps(messages, ensure_ascii=False)+'\n'+'\n'.join(strings)
    try:
        key=settings(target).api_key
    except ModelError:
        key=''
    from security.credential_payload import check as check_credentials
    check_credentials(messages,secret=key)
    home=os.environ.get('BJUT_RUNTIME_ROOT')
    if home:
        try:collector_token=(Path(home)/'private'/'collector.token').read_text('ascii').strip()
        except (OSError,UnicodeError):collector_token=''
        if collector_token:check_credentials(messages,secret=collector_token)
    if material_scope(cfg)==LIBRARY_SCOPE:
        rows=list_document_scope(target)
        approved_ids=allowed_document_ids(target,{row['id']:row for row in rows},cfg=cfg)
        forbidden=[row for row in rows if row['id'] not in approved_ids]
        # Only disabled, foreign or stale-child rows are withheld. Every enabled
        # document of this space may otherwise be used by intent, retrieval and
        # generation without per-document administration.
        approved=[row for row in rows if row['id'] in approved_ids] if forbidden else []
    else:
        approved=[]
        for ident in cfg['documents']:
            current = get_document(target, int(ident))
            if not current or not document_allowed(target, current, cfg=cfg):
                raise ModelError('cloud_material_denied')
            approved.append(current)
        forbidden=[doc for doc in list_document_bodies(target) if str(doc['id']) not in cfg['documents']]
    if forbidden:
        approved_titles={doc['title'] for doc in approved}
        approved_bodies=[doc['body'] for doc in approved]
        # A shared public title alone cannot identify a forbidden body/version.
        # Body checks and source fingerprints remain mandatory.
        for doc in forbidden:
            candidates = ([doc['title']] if doc['title'] not in approved_titles else []) + [doc['body']]
            candidates += [doc['body'][i:i+24] for i in range(0, len(doc['body']), 12)
                           if len(doc['body'][i:i+24]) >= 12]
            # A shared notice heading/boilerplate is already permitted by an exact
            # approved version. This supplementary overlap detector must not
            # override provenance checks or mistake that shared text for a
            # forbidden source.
            if any(part and part in text and not any(part in body for body in approved_bodies)
                   for part in candidates):
                raise ModelError('cloud_material_denied')
    return cfg


@contextmanager
def approved_send(target, messages):
    from agent.rag_steps import current_step
    step = current_step.get()
    if not step or Path(step['database']).resolve() != Path(target).resolve():
        raise ModelError('cloud_scope_denied')
    cfg = validate_payload(target, messages)
    check_request(target, step['request_id'])
    if cfg.get('embedding'):
        from security.cloud_embedding import require_authorization
        require_authorization(target)
    epoch=None
    if managed(cfg):
        from persistence.postgres_store import engine_for
        with engine_for(str(Path(target).resolve())).connect() as c:
            row=c.exec_driver_sql('''SELECT a.authorization_epoch,g.authorization_epoch,a.approved
                FROM cloud_batch_authorizations a JOIN cloud_request_grants g ON g.request_id=%s
                WHERE a.batch_id=%s''',(step['request_id'],cfg['batch_id'])).first()
        if not row or not row[2] or row[0]!=row[1]:raise ModelError('cloud_history_denied')
        epoch=row[0]
    grant=(str(Path(target).resolve()),cfg['nonce'])
    token = capability.set(grant+(epoch,) if managed(cfg) else grant)
    try:
        yield
    finally:
        capability.reset(token)


def permits(target):
    grant = capability.get()
    if not grant or grant[0] != str(Path(target).resolve()):return False
    cfg=configuration(target)
    if cfg.get('embedding'):
        from security.cloud_embedding import require_authorization
        require_authorization(target)
    if managed(cfg):
        from persistence.postgres_store import engine_for
        with engine_for(str(Path(target).resolve())).connect() as c:
            epoch=c.exec_driver_sql('SELECT authorization_epoch FROM cloud_batch_authorizations WHERE batch_id=%s',(cfg['batch_id'],)).scalar_one()
        if len(grant)<3 or grant[2]!=epoch:return False
    return grant[1]==cfg['nonce']


def record_provider_failure(target, response, credential=None):
    """Only fixed classifications, never the provider message or credential."""
    if not target or not configuration(target):
        return
    try:
        from agent.rag_steps import read_limited
        raw = json.loads(read_limited(response, 16000, 'model_unavailable'))
        error = raw.get('error', raw)
        code = error.get('code', error.get('Code')) if isinstance(error, dict) else None
        import re
        classification = code if isinstance(code,str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_.]{0,79}',code) else 'unclassified_provider_rejection'
        message = str(error.get('message',error.get('Message',''))) if isinstance(error,dict) else ''
        # A bounded diagnostic message is useful for parameter errors. Redact
        # credentials before it can enter even a local validation log.
        for secret in (credential, settings(target).api_key, os.environ.get('DASHSCOPE_API_KEY')):
            if secret:
                message = message.replace(secret, '[REDACTED]')
        message = re.sub(r'sk-[^\s\"\x27,;]+', '[REDACTED]', message)
        message = re.sub(r'(?i)Bearer\s+\S+', 'Bearer [REDACTED]', message)
        message = ' '.join(message.split())[:500]
        hint = next((label for phrase,label in (
            ('eligible for using the model','model_not_enabled'),
            ('good standing','account_billing_restriction'),
            ('API key','key_or_endpoint_restriction'),
            ('api key','key_or_endpoint_restriction'),
            ('workspace','workspace_restriction'),
            ('IP','ip_access_restriction'),
            ('permission','permission_restriction'),
            ('model','model_access_restriction')) if phrase in message),'unspecified')
    except Exception:
        classification = 'unclassified_provider_rejection'
        hint = 'unclassified_or_non_json_response'
        message = ''
    from core.paths import runtime_root
    from datetime import datetime, timezone
    cfg=configuration(target)
    row={'time':datetime.now(timezone.utc).isoformat(),'http_status':response.status_code,
         'provider_error_class':classification,'diagnostic_hint':hint,
         'redacted_parameter_message':message if response.status_code == 400 and cfg.get('deployment')!='managed_local' else '',
         'credential_source':cfg.get('credential_source','local_file')}
    with (runtime_root()/'runtime/cloud-provider-status.jsonl').open('a',encoding='utf-8') as stream:
        stream.write(json.dumps(row)+'\n')
    return classification
