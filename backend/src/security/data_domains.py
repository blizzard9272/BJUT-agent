"""P3.1 server-bound database spaces and persistent, fail-closed egress policy.

Each space owns an entire PostgreSQL database and uploads directory. Nothing in
an HTTP body, filename, consent record or tool argument selects that database.
Legacy P1/P2 databases remain public until explicitly upgraded; a P3 database
without a policy is unusable. No internal model route is implemented in P3.1.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import json
from pathlib import Path
from uuid import uuid4

from integrations.llm_client import ModelError
from persistence.postgres_store import engine_for, is_postgres

current_target = ContextVar('bjut_data_space_target', default=None)
KINDS = {'model', 'ocr', 'embedding_document', 'embedding_query', 'firecrawl_search',
         'firecrawl_read', 'web_http', 'trace'}
MESSAGE = '模拟内网，未连接学校内网。未配置获准模型，生成已阻止；问题、资料、历史和追踪禁止外发。'


class DomainDenied(ModelError):
    pass


def assert_target(target):
    bound = current_target.get()
    if bound is not None and Path(target).resolve() != bound:
        raise DomainDenied('space_mismatch')


@contextmanager
def space_context(target):
    target = Path(target).resolve()
    assert_target(target)
    token = current_target.set(target)
    try:
        yield
    finally:
        current_target.reset(token)


def policy(target):
    assert_target(target)
    if not is_postgres(target):
        return None  # Existing SQLite acceptance remains a legacy public path.
    with engine_for(str(Path(target).resolve())).connect() as c:
        exists = c.exec_driver_sql("SELECT to_regclass('public.p3_space')").scalar()
        if exists is None:
            descriptor = json.loads(Path(target).read_text('utf-8'))
            revision=c.exec_driver_sql('SELECT version_num FROM alembic_version').scalar_one()
            if revision in {'p3_0003','p3_0004','p3_0005','p3_0006'} or descriptor.get('data_domain') or descriptor.get('space_id'):
                raise DomainDenied('space_policy_missing')
            return None
        row = c.exec_driver_sql('SELECT * FROM p3_space WHERE singleton=1').mappings().first()
    if row is None:
        raise DomainDenied('space_policy_missing')
    result = dict(row)
    descriptor = json.loads(Path(target).read_text('utf-8'))
    if (descriptor.get('space_id', result['space_id']) != result['space_id']
            or descriptor.get('data_domain', result['data_domain']) != result['data_domain']):
        raise DomainDenied('space_mismatch')
    return result


def local_only(target):
    value = policy(target)
    return bool(value and value['data_domain'] == 'internal_simulated')


def record_denial(target, kind, code):
    # Store fixed codes only, never question, body, URL, secret or exception text.
    with engine_for(str(Path(target).resolve())).begin() as c:
        c.exec_driver_sql('''INSERT INTO p3_egress_denials(kind,code)
            SELECT %s,%s WHERE (SELECT count(*) FROM p3_egress_denials)<4096''', (kind, code))


def require_egress(kind, target=None, *, url=None):
    if kind not in KINDS:
        raise DomainDenied('egress_kind_unknown')
    target = target or current_target.get()
    if target is None:
        # CLI operations still bind to their actual ledger target. This is not
        # an authorization flag; P3 policy is reread from the database each time.
        import os
        candidate = os.environ.get('BJUT_RAG_BUDGET_DB')
        target = Path(candidate) if candidate and Path(candidate).is_file() else None
    value = policy(target) if target else None
    code = None
    if value:
        from security.cloud_scope import permits
        from security.cloud_embedding import permits as permits_embedding
        from security.web_scope import permits as permits_web
        web = kind in {'firecrawl_search', 'firecrawl_read'} and permits_web(target)
        from integrations.cloud_ocr import permits as permits_ocr
        if (kind == 'model' and permits(target)) or permits_embedding(target, kind) or (kind == 'ocr' and permits_ocr(target)):
            pass  # Target- and payload-bound model capability; all other exits stay closed.
        elif web:
            pass  # Separate public-web capability: a model grant never funds a search.
        elif value['data_domain'] == 'internal_simulated':
            code = 'internal_model_unconfigured' if kind == 'model' else 'space_egress_denied'
        elif not value['external_allowed']:
            code = 'space_egress_denied'
        elif kind == 'trace':
            code = 'external_tracing_denied'
    if url and not public_url(url):
        code = 'private_portal_denied'
    if code:
        if value:
            record_denial(target, kind, code)
        raise DomainDenied(code)


def public_url(value):
    from urllib.parse import urlsplit, unquote
    import re
    try:
        p = urlsplit(value)
        h = (p.hostname or '').lower().rstrip('.')
        private = {'my.bjut.edu.cn', 'cas.bjut.edu.cn', 'vpn.bjut.edu.cn', 'webvpn.bjut.edu.cn'}
        return (p.scheme in {'http', 'https'} and p.username is None and p.password is None
                and p.port in (None,443 if p.scheme=='https' else 80)
                and (h == 'bjut.edu.cn' or h.endswith('.bjut.edu.cn'))
                and not any(h == host or h.endswith('.' + host) for host in private)
                and not re.search(r'(?:^|/)(?:login|auth|oauth|sso|cas|vpn)(?:[/.]|$)', unquote(p.path), re.I))
    except (ValueError, TypeError):
        return False


def require_simulated(target, title, body):
    if local_only(target) and ('【模拟通知】' not in title or '【模拟通知】' not in body
                               or '非学校实际政策' not in body):
        raise DomainDenied('simulated_notice_required')


def stamp(target):
    value = policy(target)
    return {'space_id': value['space_id'], 'policy_revision': value['revision']} if value else {}


def check_stamp(target, value):
    expected = stamp(target)
    if expected and any(value.get(key) != val for key, val in expected.items()):
        raise DomainDenied('space_state_stale')


def bind_request(c, request_id, value):
    if value:
        c.execute('INSERT INTO p3_request_spaces(request_id,space_id,policy_revision) VALUES(%s,%s,%s)',
                  (request_id, value['space_id'], value['policy_revision']))


def check_request(target, request_id):
    expected = stamp(target)
    if expected:
        with engine_for(str(Path(target).resolve())).connect() as c:
            row = c.exec_driver_sql('SELECT space_id,policy_revision FROM p3_request_spaces WHERE request_id=%s',
                                   (request_id,)).mappings().first()
        check_stamp(target, dict(row) if row else {})


def initialize_space(target, domain):
    """Explicit offline administration only; no HTTP policy-loosening endpoint."""
    if domain not in {'public', 'internal_simulated'}:
        raise ValueError('Unknown data domain')
    with engine_for(str(Path(target).resolve())).begin() as c:
        existing = c.exec_driver_sql('SELECT * FROM p3_space WHERE singleton=1').mappings().first()
        if existing:
            if existing['data_domain'] != domain:
                raise ValueError('Existing space cannot be relabelled')
            return dict(existing)
        if domain == 'internal_simulated':
            for table in ('documents', 'chunks', 'embedding_cache', 'p2_threads', 'rag_requests'):
                if c.exec_driver_sql(f'SELECT count(*) FROM {table}').scalar_one():
                    raise ValueError('Internal space must be initialized empty')
            # Separate integer range as an additional guard against mistaken
            # cross-origin numeric links; database isolation remains authoritative.
            c.exec_driver_sql("SELECT setval(pg_get_serial_sequence('documents','id'),1000000000,false)")
            c.exec_driver_sql("SELECT setval(pg_get_serial_sequence('chunks','id'),1000000000,false)")
        ident = uuid4().hex
        c.exec_driver_sql('INSERT INTO p3_space(singleton,space_id,data_domain,external_allowed) VALUES(1,%s,%s,%s)',
                         (ident, domain, domain == 'public'))
        c.exec_driver_sql('''INSERT INTO p3_request_spaces SELECT request_id,%s,1 FROM p2_requests''', (ident,))
    return policy(target)


class SpaceMiddleware:
    """Pure ASGI binding survives threadpool/context propagation and cancellation."""
    def __init__(self, app, target):
        self.app, self.target = app, Path(target).resolve()

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        from starlette.responses import JSONResponse
        from urllib.parse import parse_qs
        from langsmith import tracing_context
        try:
            with space_context(self.target), tracing_context(enabled=False):
                value = policy(self.target)
                if value:
                    params = parse_qs(scope.get('query_string', b'').decode('utf-8', 'replace'))
                    headers = dict(scope['headers'])
                    if (set(params) & {'scope', 'space', 'space_id', 'domain', 'data_domain', 'allow_external_ai'}
                            or any(k in headers for k in (b'x-space-id', b'x-data-domain', b'x-scope'))):
                        raise DomainDenied('space_override_denied')
                    # No cross-origin browser data access, even on local ports.
                    origin = headers.get(b'origin')
                    own = scope.get('scheme', 'http').encode() + b'://' + headers.get(b'host', b'')
                    if origin and origin != own:
                        raise DomainDenied('space_origin_denied')
                async def scoped_send(message):
                    if value and message['type']=='http.response.start':
                        headers=list(message.get('headers',[]))
                        headers.extend([(b'x-data-space',value['space_id'].encode()),
                            (b'cache-control',b'no-store'),(b'referrer-policy',b'no-referrer')])
                        if value['data_domain']=='internal_simulated':
                            headers.append((b'content-security-policy',
                                b"default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'self'; frame-src 'self'; form-action 'self'; base-uri 'self'"))
                        message=dict(message,headers=headers)
                    await send(message)
                await self.app(scope, receive, scoped_send)
        except DomainDenied as error:
            await JSONResponse(status_code=403, content={'detail': {'code': error.code,
                'message': MESSAGE if error.code == 'internal_model_unconfigured' else '资料域或外发策略拒绝此操作。'}})(scope, receive, send)
