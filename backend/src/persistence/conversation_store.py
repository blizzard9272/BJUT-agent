"""Personal conversation catalogue; existing request receipts remain authoritative.

Schema installation is an explicit administrative operation, never startup DDL.
No model or collector is called by catalogue/history reads.
"""
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import time
from uuid import uuid4

from security.data_domains import policy, stamp, bind_request, check_request
from integrations.llm_client import ModelError
from agent.rag_state import connect, Store, STATE_VERSION, MAX_THREADS, MAX_REQUESTS_PER_THREAD

SCHEMA_VERSION = 2


def graph_version_for(target):
    """Freeze the candidate only for configured cloud conversation spaces."""
    from security.cloud_scope import configuration
    from agent.cloud_intent import EVIDENCE_GRAPH_VERSION, GRAPH_VERSION, LEGACY_GRAPH_VERSION
    from retrieval.evidence_retrieval import configuration as evidence_configuration
    if not configuration(target):
        return LEGACY_GRAPH_VERSION
    return EVIDENCE_GRAPH_VERSION if evidence_configuration(target) else GRAPH_VERSION


def personal_scope(target):
    value = policy(target) or {}
    if value.get('data_domain') != 'internal_personal' or value.get('external_allowed'):
        raise ModelError('conversation_space_denied')
    return value


def title_for(query):
    return ' '.join(query.split())[:40] or '新对话'


def upgrade(target):
    """Add catalogue and order keys, preserving every pre-existing row."""
    scope = personal_scope(target)
    with connect(target) as c, c.transaction():
        c.execute('SELECT pg_advisory_xact_lock(6806192027)')
        c.execute('''CREATE TABLE IF NOT EXISTS p33_conversation_schema (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL)''')
        row = c.execute('SELECT version FROM p33_conversation_schema WHERE singleton=1').fetchone()
        if row:
            if row['version'] == SCHEMA_VERSION:
                return
            if row['version'] != 1:
                raise ModelError('conversation_schema_mismatch')
            from conversations.conversation_memory import install_tables
            install_tables(c)
            c.execute('UPDATE p33_conversation_schema SET version=%s WHERE singleton=1', (SCHEMA_VERSION,))
            return
        c.execute('''CREATE TABLE p33_conversations (
            thread_id TEXT PRIMARY KEY REFERENCES p2_threads(thread_id), space_id TEXT NOT NULL,
            title TEXT NOT NULL, updated_at DOUBLE PRECISION NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1, deleted_at DOUBLE PRECISION)''')
        c.execute('''CREATE TABLE p33_conversation_turns (
            request_id TEXT PRIMARY KEY REFERENCES p2_requests(request_id),
            thread_id TEXT NOT NULL REFERENCES p33_conversations(thread_id),
            turn_no INTEGER NOT NULL, client_token TEXT UNIQUE,
            UNIQUE(thread_id,turn_no))''')
        c.execute('CREATE INDEX p33_conversation_order ON p33_conversations(space_id,updated_at DESC,thread_id DESC)')
        # Only adopt requests bound to this space and policy. Other IDs stay invisible.
        rows = c.execute('''SELECT r.* FROM p2_requests r JOIN p3_request_spaces s USING(request_id)
            WHERE s.space_id=%s AND s.policy_revision=%s ORDER BY r.created_at,r.request_id''',
                         (scope['space_id'], scope['revision'])).fetchall()
        counts = {}
        for row in rows:
            tid = row['thread_id']; counts[tid] = counts.get(tid, 0) + 1
            c.execute('''INSERT INTO p33_conversations(thread_id,space_id,title,updated_at)
                VALUES(%s,%s,%s,%s) ON CONFLICT(thread_id) DO UPDATE SET updated_at=EXCLUDED.updated_at''',
                      (tid, scope['space_id'], title_for(row['query']), row['created_at']))
            c.execute('INSERT INTO p33_conversation_turns(request_id,thread_id,turn_no) VALUES(%s,%s,%s)',
                      (row['request_id'], tid, counts[tid]))
        from conversations.conversation_memory import install_tables
        install_tables(c)
        c.execute('INSERT INTO p33_conversation_schema VALUES(1,%s)', (SCHEMA_VERSION,))


class Conversations:
    def __init__(self, target):
        self.target = Path(target).resolve()

    def ready(self):
        scope = personal_scope(self.target)
        with connect(self.target) as c:
            exists = c.execute("SELECT to_regclass('public.p33_conversation_schema') AS t").fetchone()['t']
            row = c.execute('SELECT version FROM p33_conversation_schema WHERE singleton=1').fetchone() if exists else None
        if not row or row['version'] != SCHEMA_VERSION:
            raise ModelError('conversation_migration_required')
        return scope

    @contextmanager
    def lease(self, thread_id):
        # Separate from the graph's own lock: encompasses validation and execution.
        key = int.from_bytes(sha256(('p33-conversation:' + thread_id).encode()).digest()[:8], 'big', signed=True)
        with connect(self.target) as c:
            if not c.execute('SELECT pg_try_advisory_lock(%s) AS ok', (key,)).fetchone()['ok']:
                raise ModelError('rag_thread_busy')
            try:
                yield
            finally:
                c.execute('SELECT pg_advisory_unlock(%s)', (key,))

    def executing(self, tid):
        try:
            with self.lease(tid):
                return False
        except ModelError as error:
            if error.code != 'rag_thread_busy':
                raise
            return True

    def _thread(self, c, tid, scope):
        row = c.execute('SELECT * FROM p33_conversations WHERE thread_id=%s AND space_id=%s AND deleted_at IS NULL',
                        (tid, scope['space_id'])).fetchone()
        if not row:
            raise ModelError('rag_thread_unknown')
        return row

    def listing(self, before=None, limit=30):
        scope = self.ready()
        with connect(self.target) as c:
            params = [scope['space_id']]
            condition = ''
            if before:
                # Stable ID cursor; timestamps remain server-owned.
                cursor = c.execute('SELECT updated_at,thread_id FROM p33_conversations WHERE thread_id=%s AND space_id=%s',
                                   (before, scope['space_id'])).fetchone()
                if not cursor:
                    raise ModelError('rag_thread_unknown')
                condition = ' AND (updated_at,thread_id)<(%s,%s)'
                params += [cursor['updated_at'], cursor['thread_id']]
            rows = c.execute('''SELECT thread_id,title,updated_at,revision FROM p33_conversations
                WHERE space_id=%s AND deleted_at IS NULL''' + condition +
                ' ORDER BY updated_at DESC,thread_id DESC LIMIT %s', (*params, limit + 1)).fetchall()
        return {'items': rows[:limit], 'next_cursor': rows[limit-1]['thread_id'] if len(rows)>limit else None,
                'space_id': scope['space_id']}

    def prepare(self, query, thread_id=None, client_token=None, web=None):
        scope = self.ready()
        graph_version = graph_version_for(self.target)
        from agent.cloud_intent import AUTO_ROUTING_GRAPHS, LEGACY_GRAPH_VERSION, routing_for
        routing = routing_for(web) if graph_version in AUTO_ROUTING_GRAPHS else None
        stored_web = web if graph_version in AUTO_ROUTING_GRAPHS else bool(web)
        tid = thread_id or uuid4().hex
        with self.lease(tid), connect(self.target) as c, c.transaction():
            c.execute('SELECT pg_advisory_xact_lock(6806192027)')
            if client_token:
                previous = c.execute('''SELECT r.request_id,r.thread_id,r.query,r.input_json FROM p33_conversation_turns t
                    JOIN p2_requests r USING(request_id) WHERE t.client_token=%s''', (client_token,)).fetchone()
                if previous:
                    self._thread(c, previous['thread_id'], scope)
                    check_request(self.target, previous['request_id'])
                    try:
                        stored_input = json.loads(previous['input_json'] or '{}')
                    except ValueError:
                        stored_input = {}
                    prior_web = stored_input.get('web')
                    prior_routing = stored_input.get('routing') or routing_for(prior_web)
                    prior_version = stored_input.get('graph_version', LEGACY_GRAPH_VERSION)
                    same_request = (previous['query'] == query
                                    and not (thread_id and previous['thread_id'] != thread_id))
                    if prior_version == graph_version and routing is not None:
                        same_request = (same_request and prior_web == stored_web
                                        and prior_routing == routing)
                    elif web is not None and prior_web is not None:
                        # An older request keeps its stored explicit flag; only an
                        # explicit disagreement from a legacy client is a conflict.
                        same_request = same_request and bool(web) == bool(prior_web)
                    if not same_request:
                        raise ModelError('rag_step_conflict')
                    return {'request_id': previous['request_id'], 'thread_id': previous['thread_id'], 'reused': True}
            if thread_id:
                self._thread(c, tid, scope)
                blocked = c.execute('''SELECT 1 FROM p2_requests WHERE thread_id=%s
                    AND status IN ('ready','running','uncertain') AND (deadline IS NULL OR deadline>%s) LIMIT 1''',
                                    (tid, time.time())).fetchone()
                if blocked:
                    raise ModelError('conversation_previous_pending')
            else:
                live = '''SELECT count(*) AS n FROM p2_threads t
                    JOIN p33_conversations c ON c.thread_id=t.thread_id
                    WHERE c.deleted_at IS NULL'''
                if c.execute(live).fetchone()['n'] >= MAX_THREADS:
                    raise ModelError('rag_state_limit')
                now = time.time()
                c.execute('INSERT INTO p2_threads(thread_id,created_at) VALUES(%s,%s)', (tid, now))
                c.execute('INSERT INTO p33_conversations(thread_id,space_id,title,updated_at) VALUES(%s,%s,%s,%s)',
                          (tid, scope['space_id'], title_for(query), now))
            count = c.execute('SELECT count(*) AS n FROM p2_requests WHERE thread_id=%s', (tid,)).fetchone()['n']
            if count >= MAX_REQUESTS_PER_THREAD:
                raise ModelError('conversation_turn_limit')
            rid = uuid4().hex
            c.execute('INSERT INTO p2_requests(request_id,thread_id,query,input_json,created_at) VALUES(%s,%s,%s,%s,%s)',
                      (rid, tid, query, json.dumps({'query': query, 'web': stored_web,
                                                   'routing': routing,
                                                   'graph_version': graph_version}, ensure_ascii=False), time.time()))
            bind_request(c, rid, stamp(self.target))
            seq = c.execute('SELECT COALESCE(max(turn_no),0)+1 AS n FROM p33_conversation_turns WHERE thread_id=%s', (tid,)).fetchone()['n']
            c.execute('INSERT INTO p33_conversation_turns(request_id,thread_id,turn_no,client_token) VALUES(%s,%s,%s,%s)',
                      (rid, tid, seq, client_token))
            from conversations.conversation_memory import freeze
            freeze(c, self.target, tid, rid, seq)
            c.execute('UPDATE p33_conversations SET updated_at=%s,revision=revision+1 WHERE thread_id=%s', (time.time(), tid))
        return {'thread_id': tid, 'request_id': rid, 'reused': False}

    def edit(self, tid, revision, title=None, delete=False):
        scope = self.ready()
        with self.lease(tid), Store(self.target).lock(tid), connect(self.target) as c, c.transaction():
            row = self._thread(c, tid, scope)
            if row['revision'] != revision:
                raise ModelError('conversation_conflict')
            c.execute('''UPDATE p33_conversations SET title=%s,deleted_at=%s,revision=revision+1
                WHERE thread_id=%s''', (title if title is not None else row['title'], time.time() if delete else None, tid))
        return {'updated': True}

    def run(self, query, thread_id, request_id, explicit_retry=False, web=None):
        scope = self.ready()
        if not thread_id or not request_id:
            raise ModelError('rag_request_unknown')
        with self.lease(thread_id):
            with connect(self.target) as c:
                self._thread(c, thread_id, scope)
                row = c.execute('SELECT request_id,input_json FROM p33_conversation_turns t JOIN p2_requests r USING(request_id) '
                                'WHERE t.request_id=%s AND t.thread_id=%s', (request_id, thread_id)).fetchone()
                if not row:
                    raise ModelError('rag_request_unknown')
                try:
                    request_input = json.loads(row['input_json'] or '{}')
                except ValueError:
                    request_input = {}
                client_web = web
                if web is None:
                    web = request_input.get('web') is True
                from agent.cloud_intent import LEGACY_GRAPH_VERSION, AUTO_ROUTING_GRAPHS, routing_for
                graph_version = request_input.get('graph_version', LEGACY_GRAPH_VERSION)
                stored_web = request_input.get('web') if 'web' in request_input else None
                if graph_version in AUTO_ROUTING_GRAPHS:
                    routing = request_input.get('routing') or routing_for(stored_web)
                    if client_web is not None and stored_web is None:
                        raise ModelError('rag_step_conflict')
                    if client_web is not None and stored_web is not None and bool(client_web) != bool(stored_web):
                        raise ModelError('rag_step_conflict')
                else:
                    routing = None
                    if client_web is not None and bool(client_web) != (stored_web is True):
                        raise ModelError('rag_step_conflict')
                    web = stored_web is True
            from agent.rag_agent import ask
            from agent.rag_graph import error_result
            from persistence.rag_budget import BudgetError
            from conversations.conversation_memory import current_turn, load, finish
            token = None
            try:
                Store(self.target).get(request_id, thread_id)
                token = current_turn.set(load(self.target, request_id, thread_id))
                try:
                    if graph_version in AUTO_ROUTING_GRAPHS:
                        result = ask(query, self.target, thread_id=thread_id, request_id=request_id,
                                     explicit_retry=explicit_retry, routing=routing,
                                     graph_version=graph_version)
                    else:
                        result = ask(query, self.target, thread_id=thread_id, request_id=request_id,
                                     explicit_retry=explicit_retry, web=bool(web), graph_version=graph_version)
                except (ModelError, BudgetError) as error:
                    # Pre-send refusals (web disabled, quota, missing configuration)
                    # become a stored failure instead of a request stuck in running.
                    result = error_result(query, getattr(error, 'code', 'rag_unavailable'))
                    try:
                        Store(self.target).completed(request_id, result)
                    except ModelError:
                        pass
                finish(self.target, request_id, thread_id, result)
                return result
            finally:
                if token is not None:
                    current_turn.reset(token)

    def project(self, row, running):
        check_request(self.target, row['request_id'])
        expired = row['deadline'] is not None and time.time() >= row['deadline']
        status = row['status']
        if status != 'done':
            status = 'running' if running else ('expired' if expired else 'paused')
        result = None; sources_valid = True
        if row['result_json']:
            result = deepcopy(json.loads(row['result_json']))
            from agent.rag_graph import validate_sources
            try:
                validate_sources(result.get('sources', []), self.target)
                validate_sources(result.get('retrieval', {}).get('hits', []), self.target)
            except ModelError:
                sources_valid = False
                # Revoked source text is not leaked via history or a stale drawer.
                result = None
            if result is not None:
                from agent.personal_graph import present_sources
                present_sources(result, self.target)
                agent = result.get('agent') or {}
                kept = {key: result[key] for key in ('kind','query','status','message','paragraphs','sources','unknowns','retrieval','error_code') if key in result}
                public = {key: agent[key] for key in ('web','web_notice','model_location','candidate',
                                                     'history_compatibility') if key in agent}
                if public:
                    kept['agent'] = public
                result = kept
        try:
            stored = json.loads(row['input_json'] or '{}')
        except (KeyError, ValueError):
            stored = {}
        web = isinstance(stored, dict) and stored.get('web') is True
        routing = (stored.get('routing') if isinstance(stored, dict) else None)
        if routing is None:
            from agent.cloud_intent import routing_for
            routing = routing_for(stored.get('web') if isinstance(stored, dict) and 'web' in stored else None)
        return {'request_id': row['request_id'], 'thread_id': row['thread_id'], 'turn_no': row['turn_no'],
                'query': row['query'], 'created_at': row['created_at'], 'status': status, 'web': web,
                'routing': routing,
                'can_retry': not running and not expired and row['status'] != 'done',
                'explicit_retry': row['status'] in {'uncertain','running'}, 'sources_valid': sources_valid, 'result': result}

    def turns(self, tid, before=None, limit=10):
        scope = self.ready()
        with connect(self.target) as c:
            meta = self._thread(c, tid, scope)
            rows = c.execute('''SELECT r.*,t.turn_no FROM p33_conversation_turns t JOIN p2_requests r USING(request_id)
                WHERE t.thread_id=%s AND (%s::integer IS NULL OR t.turn_no<%s)
                ORDER BY t.turn_no DESC LIMIT %s''', (tid, before, before, limit + 1)).fetchall()
        running = self.executing(tid)
        selected = rows[:limit]
        from retrieval.search import history_evidence_scope
        with history_evidence_scope():
            items = [self.project(row, running and row['status'] == 'running' and
                                  (row['deadline'] or 0)>time.time()) for row in reversed(selected)]
        return {'conversation': {key: meta[key] for key in ('thread_id','title','revision')},
                'items': items,
                'next_cursor': selected[-1]['turn_no'] if len(rows)>limit else None,
                'request_limit': MAX_REQUESTS_PER_THREAD}
