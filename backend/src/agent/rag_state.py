"""Short PostgreSQL transactions; no network request is held in a transaction."""
from contextlib import contextmanager
from hashlib import sha256
import json,time
from pathlib import Path
from uuid import uuid4
from functools import lru_cache
import psycopg
from psycopg_pool import ConnectionPool
from psycopg.rows import dict_row
from sqlalchemy.engine import make_url
from langgraph.checkpoint.postgres import PostgresSaver
from integrations.llm_client import ModelError
from persistence.postgres_store import configuration
from agent.rag_steps import current_step

STATE_VERSION=1
MAX_THREADS=500
MAX_REQUESTS_PER_THREAD=32
MAX_EVENTS_PER_REQUEST=96


def request_duration(target):
    """Cloud intent, retrieval, generation and review share one bounded window."""
    from security.data_domains import policy
    if (policy(target) or {}).get('data_domain') != 'internal_personal':
        return 110
    from security.cloud_scope import configuration as cloud_policy
    return 600 if cloud_policy(target) else 300
CHECKPOINT_TABLES={'checkpoints','checkpoint_blobs','checkpoint_writes','checkpoint_migrations'}

class StepUncertain(ModelError):
    pass

@lru_cache(maxsize=16)
def _pool(target):
    u=make_url(configuration(target)['url'])
    return ConnectionPool(kwargs=dict(host=u.host,port=u.port,dbname=u.database,user=u.username,password=u.password,
        autocommit=True,row_factory=dict_row,connect_timeout=5,application_name='bjut-p2'),
        min_size=0,max_size=12,max_idle=30,timeout=5,open=True)

def connect(target):
    from security.data_domains import assert_target
    assert_target(target)
    return _pool(str(Path(target).resolve())).connection()

def setup(target):
    """Explicit migration command only; indexes require autocommit."""
    with connect(target) as c:
        PostgresSaver(c).setup()
    assert_ready(target)

def assert_ready(target):
    with connect(target) as c:
        version=c.execute('SELECT version_num FROM alembic_version').fetchone()['version_num']
        tables={r['table_name'] for r in c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")}
        if version not in {'p2_0002','p3_0003','p3_0004','p3_0005','p3_0006'} or not CHECKPOINT_TABLES.issubset(tables):
            raise RuntimeError('P2 state migration required; run tools/p2_database.py upgrade explicitly')
        applied=[row['v'] for row in c.execute('SELECT v FROM checkpoint_migrations ORDER BY v')]
        if applied!=list(range(len(PostgresSaver.MIGRATIONS))):
            raise RuntimeError('P2 checkpoint migration incomplete; run explicit upgrade')

class Store:
    def __init__(self,target): self.target=Path(target).resolve()
    @contextmanager
    def lock(self,thread):
        key=int.from_bytes(sha256(('p2:'+thread).encode()).digest()[:8],'big',signed=True)
        with connect(self.target) as c:
            if not c.execute('SELECT pg_try_advisory_lock(%s) AS locked',(key,)).fetchone()['locked']:
                raise ModelError('rag_thread_busy')
            try: yield
            finally: c.execute('SELECT pg_advisory_unlock(%s)',(key,))
    def create(self,query,history=None,thread_id=None):
        from security.data_domains import stamp, bind_request
        space = stamp(self.target)
        # Opaque IDs are capabilities in this single-user localhost application.
        # Client history is never authoritative evidence and is not persisted.
        with connect(self.target) as c, c.transaction():
            c.execute('SELECT pg_advisory_xact_lock(6806192027)')
            if thread_id:
                thread=c.execute('SELECT * FROM p2_threads WHERE thread_id=%s',(thread_id,)).fetchone()
                if thread is None or thread['state_version']!=STATE_VERSION: raise ModelError('rag_thread_unknown')
            else:
                if c.execute('SELECT count(*) AS n FROM p2_threads').fetchone()['n']>=MAX_THREADS:
                    raise ModelError('rag_state_limit')
                thread_id=uuid4().hex
                c.execute('INSERT INTO p2_threads(thread_id,created_at) VALUES(%s,%s)',(thread_id,time.time()))
            if c.execute('SELECT count(*) AS n FROM p2_requests WHERE thread_id=%s',(thread_id,)).fetchone()['n']>=MAX_REQUESTS_PER_THREAD:
                raise ModelError('rag_state_limit')
            request_id=uuid4().hex
            c.execute('INSERT INTO p2_requests(request_id,thread_id,query,input_json,created_at) VALUES(%s,%s,%s,%s,%s)',
                (request_id,thread_id,query,json.dumps({'query':query},ensure_ascii=False),time.time()))
            bind_request(c,request_id,space)
        return {'request_id':request_id,'thread_id':thread_id,'state_version':STATE_VERSION}
    def get(self,request_id,thread_id):
        with connect(self.target) as c:
            row=c.execute('SELECT * FROM p2_requests WHERE request_id=%s AND thread_id=%s',(request_id,thread_id)).fetchone()
        if row is None or row['state_version']!=STATE_VERSION: raise ModelError('rag_request_unknown')
        from security.data_domains import check_request
        check_request(self.target,request_id)
        return row
    def history(self,thread_id):
        with connect(self.target) as c:
            row=c.execute('SELECT history_json FROM p2_threads WHERE thread_id=%s',(thread_id,)).fetchone()
        if row is None:raise ModelError('rag_thread_unknown')
        from security.data_domains import check_request
        result=[]
        for turn in json.loads(row['history_json'])[-2:]:
            try:check_request(self.target,turn['request_id'])
            except ModelError:continue
            result.append(turn)
        return result
    def started(self,request_id):
        duration = request_duration(self.target)
        with connect(self.target) as c:
            row=c.execute("UPDATE p2_requests SET status='running',deadline=COALESCE(deadline,%s) WHERE request_id=%s RETURNING deadline",(time.time()+duration,request_id)).fetchone()
        return row['deadline']
    def retry(self,request_id):
        from security.data_domains import check_request
        check_request(self.target,request_id)
        # Explicit retry keeps logical-step identity and all previous attempts.
        with connect(self.target) as c, c.transaction():
            if c.execute("SELECT to_regclass('public.p32_local_calls') AS t").fetchone()['t']:
                c.execute("UPDATE p32_local_calls SET status='uncertain',error_code=COALESCE(error_code,'local_process_interrupted') WHERE status='started' AND request_id=%s",(request_id,))
            c.execute("UPDATE rag_requests SET status='uncertain',settled_at=%s WHERE status='reserved' AND request_id IN (SELECT ledger_id FROM p2_attempts WHERE request_id=%s)",(str(time.time()),request_id))
            c.execute("UPDATE p2_steps SET status='ready',attempt=attempt+1,result_json=NULL WHERE request_id=%s AND status IN ('pending','uncertain')",(request_id,))
            c.execute("UPDATE p2_requests SET status='ready',error_code=NULL WHERE request_id=%s",(request_id,))
        # The original total deadline and per-answer limits are never reset.
    def block(self,request_id,code):
        with connect(self.target) as c:
            c.execute("UPDATE p2_requests SET status='uncertain',error_code=%s WHERE request_id=%s",(code,request_id))
    def completed(self,request_id,result):
        from security.data_domains import check_request
        check_request(self.target,request_id)
        with connect(self.target) as c, c.transaction():
            row=c.execute('SELECT * FROM p2_requests WHERE request_id=%s FOR UPDATE',(request_id,)).fetchone()
            if row['status']=='done': return
            c.execute("UPDATE p2_requests SET status='done',result_json=%s WHERE request_id=%s",(json.dumps(result,ensure_ascii=False),request_id))
            # Store at most two turns, with source snapshots; revalidate before reuse.
            thread=c.execute('SELECT history_json FROM p2_threads WHERE thread_id=%s FOR UPDATE',(row['thread_id'],)).fetchone()
            history=json.loads(thread['history_json'])
            if result['status']=='ok':
                history=(history+[{'query':row['query'],'answer':'\n'.join(p['text'] for p in result['paragraphs'])[:1200],
                    'sources':result['sources'],'request_id':request_id}])[-2:]
                c.execute('UPDATE p2_threads SET history_json=%s WHERE thread_id=%s',(json.dumps(history,ensure_ascii=False),row['thread_id']))
    def counts(self,request_id):
        with connect(self.target) as c:
            rows=c.execute('SELECT r.provider,a.step_key,count(*) AS n FROM p2_attempts a JOIN rag_requests r ON r.request_id=a.ledger_id WHERE a.request_id=%s GROUP BY r.provider,a.step_key',(request_id,)).fetchall()
        from integrations.local_model import local_counts
        rows += local_counts(self.target,request_id)
        return {name:sum(r['n'] for r in rows if r['provider']==name) for name in ['model','embedding','firecrawl_search','firecrawl_read']} | {
            'planning':sum(r['n'] for r in rows if r['provider']=='model' and r['step_key'].startswith('plan:')),
            'formatting':sum(r['n'] for r in rows if r['provider']=='model' and r['step_key'] in {'format','answer'})}
    def done_step(self,request_id,key):
        with connect(self.target) as c:
            row=c.execute('SELECT status FROM p2_steps WHERE request_id=%s AND step_key=%s',(request_id,key)).fetchone()
        return bool(row and row['status']=='done')
    def event(self,request_id,node,status,elapsed_ms,detail):
        with connect(self.target) as c:
            c.execute('''INSERT INTO p2_events(request_id,node,status,elapsed_ms,detail_json,created_at)
                SELECT %s,%s,%s,%s,%s,%s WHERE (SELECT count(*) FROM p2_events WHERE request_id=%s)<%s''',
                (request_id,node,status,elapsed_ms,json.dumps(detail),time.time(),request_id,MAX_EVENTS_PER_REQUEST))
    def step(self,request_id,key,payload,deadline,function):
        from security.data_domains import check_request
        check_request(self.target,request_id)
        checksum=sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        with connect(self.target) as c, c.transaction():
            row=c.execute('SELECT * FROM p2_steps WHERE request_id=%s AND step_key=%s FOR UPDATE',(request_id,key)).fetchone()
            if row:
                if row['input_hash']!=checksum: raise ModelError('rag_step_conflict')
                if row['status']=='done': return json.loads(row['result_json'])
                if row['status']!='ready':
                    if c.execute("SELECT to_regclass('public.p32_local_calls') AS t").fetchone()['t']:
                        c.execute("UPDATE p32_local_calls SET status='uncertain',error_code=COALESCE(error_code,'local_process_interrupted') WHERE status='started' AND request_id=%s AND step_key=%s",(request_id,key))
                    c.execute("UPDATE rag_requests SET status='uncertain',settled_at=%s WHERE status='reserved' AND request_id IN (SELECT ledger_id FROM p2_attempts WHERE request_id=%s AND step_key=%s)",(str(time.time()),request_id,key))
                    c.execute("UPDATE p2_steps SET status='uncertain' WHERE request_id=%s AND step_key=%s",(request_id,key))
                    uncertain=True
                else: uncertain=False
                attempt=row['attempt']
            else:
                uncertain=False;attempt=1
                c.execute("INSERT INTO p2_steps(request_id,step_key,input_hash,status,started_at) VALUES(%s,%s,%s,'ready',%s)",(request_id,key,checksum,time.time()))
            if not uncertain:
                c.execute("UPDATE p2_steps SET status='pending',started_at=%s WHERE request_id=%s AND step_key=%s",(time.time(),request_id,key))
        if uncertain: raise StepUncertain('rag_step_uncertain')
        token=current_step.set({'database':str(self.target),'request_id':request_id,'key':key,'attempt':attempt,'deadline':deadline})
        try:
            result=function()
        except Exception as error:
            from retrieval.search import IndexUnavailable
            code=getattr(error,'code','local_index_unavailable' if isinstance(error,IndexUnavailable) else 'rag_step_uncertain')
            with connect(self.target) as c:
                sent=c.execute('SELECT count(*) AS n FROM p2_attempts WHERE request_id=%s AND step_key=%s AND attempt=%s',(request_id,key,attempt)).fetchone()['n']
                from integrations.local_model import local_attempt_sent
                sent += local_attempt_sent(self.target,request_id,key,attempt)
                c.execute("UPDATE p2_steps SET status=%s,error_code=%s,ended_at=%s WHERE request_id=%s AND step_key=%s",('uncertain' if sent else 'failed',code,time.time(),request_id,key))
            if not sent:raise ModelError(code) from None
            raise StepUncertain(code) from None
        finally: current_step.reset(token)
        # A crash before this short commit leaves pending: never automatically resend.
        with connect(self.target) as c:
            c.execute("UPDATE p2_steps SET status='done',result_json=%s,ended_at=%s WHERE request_id=%s AND step_key=%s",(json.dumps(result,ensure_ascii=False),time.time(),request_id,key))
        return result
