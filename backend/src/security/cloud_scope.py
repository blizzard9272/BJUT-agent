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


def validate_policy_shape(value,target,*,managed=False):
    """Validate local administration input without creating authorization or traffic."""
    from decimal import Decimal
    if (value.get('version')!=2 or value.get('deployment')!='managed_local'
        or Path(value['target']).resolve()!=Path(target).resolve() or not isinstance(value['documents'],dict)
        or any(not str(i).isdigit() or not isinstance(h,str) or len(h)!=64 for i,h in value['documents'].items())
        or type(value['max_calls']) is not int or not 1<=value['max_calls']<=200 or value.get('data_class')!='explicit_authorized'
        or any(not isinstance(value.get(k),str) or not value[k] for k in ('batch_id','space_id','nonce'))
        or type(value.get('policy_revision')) is not int or value['policy_revision']<1):
        raise ValueError('managed_policy_invalid')
    purposes=value['purposes']
    if not isinstance(purposes,dict) or set(purposes)!={'document','query','context','history'} or any(type(v) is not bool for v in purposes.values()):raise ValueError('managed_purposes_invalid')
    limits=value['batch_limits']
    for key in ('max_embedding_requests','max_embedding_items','max_embedding_token_upper_bound'):
        if type(limits[key]) is not int or not 0<=limits[key]<=10_000_000:raise ValueError('managed_budget_invalid')
    cost=Decimal(limits['max_cost_yuan'])
    if not cost.is_finite() or not 0<=cost<=1000:raise ValueError('managed_budget_invalid')
    if value['model']!='deepseek-v4-pro-0813':raise ValueError('managed_model_mismatch')
    for key,minimum in [('input_yuan_per_million',9),('output_yuan_per_million',27)]:
        price=Decimal(value[key])
        if not price.is_finite() or price<minimum:raise ValueError('managed_price_invalid')
    Settings('local-shape-check',value['model'],value['base_url'],value['region']).validate()
    emb=value['embedding']
    from integrations.embedding_client import EmbeddingSettings
    if emb['provider']!='bailian' or emb['dimensions']!=1024:raise ValueError('managed_embedding_invalid')
    EmbeddingSettings(api_key='local-shape-check',enabled=True,model=emb['model'],dimensions=emb['dimensions'],
        region=emb['region'],base_url=emb['base_url'],min_similarity=emb.get('min_similarity',.55)).validate()


def configuration(target):
    filename = os.environ.get('BJUT_CLOUD_POLICY_FILE')
    if not filename:
        return None
    try:
        value = json.loads(Path(filename).read_text('utf-8'))
        if (value['version'] not in (1, 2) or Path(value['target']).resolve() != Path(target).resolve()
                or value['data_class'] != ('public_synthetic_only' if value['version']==1 else 'explicit_authorized')
                or not isinstance(value['documents'],dict) or (value['version']==1 and not value['documents'])
                or not 1 <= value['max_calls'] <= (200 if value['version']==2 else 30)
                or not 5 <= value.get('request_timeout_seconds',30) <= 120):
            raise ValueError()
        if value['version']==2:
            # Legacy policies retain their synthetic boundary. Managed policies
            # require a migrated database and explicit local registration below.
            project_root=Path(os.environ.get('BJUT_VERSION_FILE',str(Path(__file__).resolve().parents[3]/'VERSION'))).resolve().parent
            if not (project_root/'scripts/project.ps1').is_file():raise ValueError()
            trial_root=project_root/'var'/'trials'
            if value.get('deployment')=='managed_local':
                validate_policy_shape(value,target,managed=True)
            elif (value.get('deployment') is not None or os.environ.get('BJUT_EXPERIMENTAL_CLOUD_DAILY')!='synthetic_only'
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


def document_allowed(target, document):
    cfg = configuration(target)
    allowed=bool(cfg and document.get('enabled') and cfg['documents'].get(str(document['id']))
                == document.get('content_fingerprint') and document.get('space_id', cfg['space_id']) == cfg['space_id'])
    if allowed and cfg.get('version')==2:
        from persistence.asset_store import validate_child
        try:validate_child(target,document['id'])
        except (ValueError,OSError):return False
    return allowed


def check_request(target, request_id):
    """Reject imported/pre-cloud conversation lineage before understanding history."""
    cfg = configuration(target)
    if not cfg:
        return
    if cfg.get('version')==2:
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
            if previous and (not cfg['purposes']['history'] or any(r[1]!=fingerprint or r[2]!=epoch for r in previous)):
                raise ModelError('cloud_history_denied')
            existing=c.exec_driver_sql('SELECT policy_hash,authorization_epoch FROM cloud_request_grants WHERE request_id=%s',(request_id,)).first()
            if existing and (existing[0]!=fingerprint or existing[1]!=epoch):raise ModelError('cloud_history_denied')
            c.exec_driver_sql('INSERT INTO cloud_request_grants(request_id,policy_hash,authorization_epoch) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',(request_id,fingerprint,epoch))
        return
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


def validate_payload(target, messages):
    """Defense in depth against disallowed source text in query/context/tool output."""
    cfg = configuration(target)
    if cfg.get('version')==2:
        from security.cloud_embedding import require_authorization
        require_authorization(target)
    from persistence.storage import list_documents, get_document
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
    approved_titles=set()
    approved_bodies=[]
    for ident, fingerprint in cfg['documents'].items():
        current = get_document(target, int(ident))
        if not current or not document_allowed(target, current):
            raise ModelError('cloud_material_denied')
        approved_titles.add(current['title'])
        approved_bodies.append(current['body'])
    # All sources are checked locally. Never emit a rejected value into errors/logs.
    for summary in list_documents(target):
        doc = get_document(target, summary['id'])
        # Exact approved versions were just checked above; do not reload the
        # entire deployment policy for every other document in this same check.
        if str(doc['id']) in cfg['documents']:
            continue
        # A shared public title alone cannot identify a forbidden body/version.
        # Body checks and source fingerprints remain mandatory.
        candidates = ([doc['title']] if doc['title'] not in approved_titles else []) + [doc['body']]
        candidates += [doc['body'][i:i+24] for i in range(0, len(doc['body']), 12)
                       if len(doc['body'][i:i+24]) >= 12]
        # A shared notice heading/boilerplate is already permitted by the exact
        # approved version. This supplementary overlap detector must not override
        # provenance checks or mistake that shared text for a forbidden source.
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
    if cfg.get('version')==2:
        from persistence.postgres_store import engine_for
        with engine_for(str(Path(target).resolve())).connect() as c:
            row=c.exec_driver_sql('''SELECT a.authorization_epoch,g.authorization_epoch,a.approved
                FROM cloud_batch_authorizations a JOIN cloud_request_grants g ON g.request_id=%s
                WHERE a.batch_id=%s''',(step['request_id'],cfg['batch_id'])).first()
        if not row or not row[2] or row[0]!=row[1]:raise ModelError('cloud_history_denied')
        epoch=row[0]
    grant=(str(Path(target).resolve()),cfg['nonce'])
    token = capability.set(grant+(epoch,) if cfg.get('version')==2 else grant)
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
    if cfg.get('version')==2:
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
