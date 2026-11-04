"""Personal-only issue events and idempotent recovery receipts; no startup DDL."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from agent.rag_state import connect
from security.data_domains import policy

VERSION = 1


def now():
    return datetime.now(timezone.utc).isoformat()


def identity(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def upgrade(target):
    scope = policy(target) or {}
    if scope.get('data_domain') != 'internal_personal' or scope.get('external_allowed'):
        raise ValueError('processing_space_denied')
    with connect(target) as c, c.transaction():
        c.execute('SELECT pg_advisory_xact_lock(6806281015)')
        c.execute('''CREATE TABLE IF NOT EXISTS p33_processing_schema (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),version INTEGER NOT NULL)''')
        row=c.execute('SELECT version FROM p33_processing_schema WHERE singleton=1').fetchone()
        if row:
            if row['version']!=VERSION: raise ValueError('processing_schema_mismatch')
            return
        c.execute('''CREATE TABLE p33_processing_issues (
            id TEXT PRIMARY KEY,group_name TEXT NOT NULL,stage TEXT NOT NULL,reason TEXT NOT NULL,
            state TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 1,title TEXT NOT NULL,
            category TEXT,document_id INTEGER,document_fingerprint TEXT,run_id TEXT,
            first_seen_at TIMESTAMPTZ NOT NULL,last_seen_at TIMESTAMPTZ NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',resolved_at TIMESTAMPTZ)''')
        c.execute('''CREATE TABLE p33_processing_attempts (
            request_id TEXT PRIMARY KEY,issue_id TEXT NOT NULL REFERENCES p33_processing_issues(id),
            action TEXT NOT NULL,status TEXT NOT NULL,started_at TIMESTAMPTZ NOT NULL,
            ended_at TIMESTAMPTZ,result_json TEXT NOT NULL DEFAULT '{}')''')
        c.execute('CREATE INDEX p33_processing_attempt_issue ON p33_processing_attempts(issue_id,started_at)')
        c.execute('INSERT INTO p33_processing_schema VALUES(1,%s)',(VERSION,))


TRANSIENT={'navigation_timeout','navigation_failed','destination_connect_failed','proxy_connection_failed',
    'proxy_tunnel_failed','dns_resolution_failed','read_failed','notice_detail_unrecognized'}
RESTRICTED={'destination_scope_denied','destination_address_unsafe','external_destination_blocked'}


def classification(reason, stage, *, confirmed=False):
    if confirmed or reason in RESTRICTED:
        return {'type':'已确认受限','status':'不可自动恢复','tone':'neutral','action':None,
                'explanation':'当前许可不允许读取；保留缺口，不自动增加目的地许可。'}
    if reason in {'unverified_destination_blocked','destination_unverified','destination_dns_changed'}:
        return {'type':'拦截待核实','status':'待核验','tone':'warning','action':None,
                'explanation':'先核对拦截证据与精确目的地；浏览器拦截本身不能证明具体访问限制。'}
    if reason in {'login_required','browser_disconnected','browser_closed','collector_unavailable'}:
        return {'type':'连接待恢复','status':'待连接','tone':'warning','action':None,
                'explanation':'请到连接设置打开专用Edge，由本人登录并检查连接；已存资料仍保留。'}
    if stage=='store':
        return {'type':'保存失败','status':'待恢复','tone':'error','action':'恢复入库',
                'explanation':'读取已完成，保存未完成；优先校验本机快照再恢复，避免重复采集。'}
    if stage=='keyword':
        return {'type':'索引失败','status':'待恢复','tone':'error','action':'恢复索引',
                'explanation':'正文已保存。关键词索引按整个资料域校验／必要时重建，不重新采集通知。'}
    if stage=='vector':
        return {'type':'向量未就绪','status':'已降级','tone':'warning','action':'补建本地向量',
                'explanation':'关键词检索可用；仅补齐当前来源版本缺失的本地向量，不使用云端模型。'}
    if stage=='source':
        return {'type':'来源待核对','status':'待核验','tone':'warning','action':None,
                'explanation':'本轮列表未确认原资料来源；保留已存版本，不按标题猜测或删除。'}
    if stage=='attachment':
        if reason=='attachment_format_not_covered':
            return {'type':'图片／附件未覆盖','status':'能力限制','tone':'neutral','action':None,
                    'explanation':'当前未识别这些图片或附件的正文，未执行OCR；此项是覆盖能力限制，不等同于网络读取失败。'}
        return {'type':'附件未完整','status':'待补齐','tone':'warning','action':None,
                'explanation':'正文与附件覆盖分别记录；当前证据不足以安全独立恢复附件，请核对运行详情。'}
    if reason in TRANSIENT:
        return {'type':'读取未完成','status':'待重试','tone':'warning','action':'重试这一条',
                'explanation':'仅在原许可和来源指纹核验通过后，有界重读这个条目一次。'}
    return {'type':'结构或身份待核对','status':'待核验','tone':'neutral','action':None,
            'explanation':'缺少可靠的结构或来源身份，需核对诊断后处理；不进行猜测点击。'}


class ProcessingStore:
    def __init__(self, target, home):
        self.target=Path(target); self.home=Path(home)

    def ready(self):
        scope=policy(self.target) or {}
        if scope.get('data_domain')!='internal_personal' or scope.get('external_allowed'):
            raise ValueError('processing_space_denied')
        with connect(self.target) as c:
            if not c.execute("SELECT to_regclass('public.p33_processing_schema') AS t").fetchone()['t']:
                raise ValueError('processing_upgrade_required')
            if c.execute('SELECT version FROM p33_processing_schema WHERE singleton=1').fetchone()['version']!=VERSION:
                raise ValueError('processing_schema_mismatch')

    def snapshot(self, notice):
        raw=json.dumps(notice,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')
        if len(raw)>25*1024*1024: raise ValueError('processing_snapshot_too_large')
        digest=sha256(raw).hexdigest(); folder=self.home/'private'/'processing-snapshots'
        folder.mkdir(parents=True,exist_ok=True)
        p=folder/(digest+'.json')
        if not p.exists():
            tmp=folder/(uuid4().hex+'.tmp')
            tmp.write_bytes(raw);tmp.replace(p)
        return digest

    def load_snapshot(self,digest):
        import re
        if not re.fullmatch('[a-f0-9]{64}',str(digest)):raise ValueError('processing_snapshot_invalid')
        raw=(self.home/'private'/'processing-snapshots'/(digest+'.json')).read_bytes()
        if sha256(raw).hexdigest()!=digest:raise ValueError('processing_snapshot_changed')
        return json.loads(raw)

    def record(self, *, stage, reason, source, title='', category=None, document_id=None,
               fingerprint=None, run_id=None, payload=None, event=None, issue_id=None):
        self.ready()
        key=issue_id or identity(stage,source,fingerprint)
        group='ingestion' if stage in {'store','keyword','vector'} else 'collection'
        with connect(self.target) as c,c.transaction():
            c.execute('''INSERT INTO p33_processing_issues
                (id,group_name,stage,reason,state,title,category,document_id,document_fingerprint,run_id,
                 first_seen_at,last_seen_at,payload_json)
                VALUES(%s,%s,%s,%s,'pending',%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(id) DO UPDATE SET reason=EXCLUDED.reason,last_seen_at=EXCLUDED.last_seen_at,
                run_id=EXCLUDED.run_id,payload_json=EXCLUDED.payload_json,
                state=CASE WHEN p33_processing_issues.state='running' THEN 'running' ELSE 'pending' END,
                resolved_at=NULL,revision=p33_processing_issues.revision+1''',
                (key,group,stage,reason,title or '未取得可靠标题',category,document_id,fingerprint,run_id,now(),now(),
                 json.dumps(payload or {},ensure_ascii=False)))
            request=identity('observed',key,event or run_id or reason)[:32]
            c.execute('''INSERT INTO p33_processing_attempts(request_id,issue_id,action,status,started_at,ended_at,result_json)
                VALUES(%s,%s,'observed','failed',%s,%s,%s) ON CONFLICT DO NOTHING''',
                (request,key,now(),now(),json.dumps({'code':reason})))
        return key

    @staticmethod
    def decode(row):
        if not row:return None
        value=dict(row);value['payload']=json.loads(value.pop('payload_json'))
        for key in ['first_seen_at','last_seen_at','resolved_at']:
            if value.get(key):value[key]=value[key].isoformat()
        return value

    def rows(self):
        self.ready()
        with connect(self.target) as c:
            return [self.decode(r) for r in c.execute('SELECT * FROM p33_processing_issues ORDER BY last_seen_at DESC,id').fetchall()]

    def get(self,key):
        with connect(self.target) as c:
            return self.decode(c.execute('SELECT * FROM p33_processing_issues WHERE id=%s',(key,)).fetchone())

    def attempts(self,key):
        with connect(self.target) as c:
            return [dict(request_id=r['request_id'],action=r['action'],status=r['status'],
                started_at=r['started_at'].isoformat(),ended_at=r['ended_at'].isoformat() if r['ended_at'] else None,
                result=json.loads(r['result_json'])) for r in c.execute(
                'SELECT * FROM p33_processing_attempts WHERE issue_id=%s ORDER BY started_at,request_id',(key,)).fetchall()]

    def request(self,request_id):
        with connect(self.target) as c:
            row=c.execute('SELECT * FROM p33_processing_attempts WHERE request_id=%s',(request_id,)).fetchone()
        if not row:return None
        return {'request_id':row['request_id'],'issue_id':row['issue_id'],'status':row['status'],
                'action':row['action'],
                'result':json.loads(row['result_json'])}

    def claim(self,key,revision,request_id):
        with connect(self.target) as c,c.transaction():
            old=c.execute('SELECT * FROM p33_processing_attempts WHERE request_id=%s',(request_id,)).fetchone()
            if old:
                if old['issue_id']!=key or old['action']!='recover':raise ValueError('recovery_request_conflict')
                return False
            row=c.execute('SELECT state,revision FROM p33_processing_issues WHERE id=%s FOR UPDATE',(key,)).fetchone()
            if not row or row['revision']!=revision:raise ValueError('processing_issue_changed')
            if row['state'] in {'running','resolved'}:raise ValueError('processing_issue_not_pending')
            c.execute('''INSERT INTO p33_processing_attempts(request_id,issue_id,action,status,started_at)
                VALUES(%s,%s,'recover','running',%s)''',(request_id,key,now()))
            c.execute("UPDATE p33_processing_issues SET state='running',revision=revision+1 WHERE id=%s",(key,))
        return True

    def finish(self,key,request_id,*,success,result):
        with connect(self.target) as c,c.transaction():
            c.execute('''UPDATE p33_processing_attempts SET status=%s,ended_at=%s,result_json=%s
                WHERE request_id=%s AND issue_id=%s AND status='running' ''',
                ('complete' if success else 'failed',now(),json.dumps(result),request_id,key))
            c.execute('''UPDATE p33_processing_issues SET state=%s,revision=revision+1,
                resolved_at=%s,last_seen_at=%s WHERE id=%s AND state='running' ''',
                ('resolved' if success else 'pending',now() if success else None,now(),key))

    def recover_interrupted(self):
        self.ready()
        with connect(self.target) as c,c.transaction():
            c.execute("UPDATE p33_processing_attempts SET status='uncertain',ended_at=%s,result_json=%s WHERE status='running'",
                (now(),json.dumps({'code':'process_stopped','retry_requires_explicit_action':True})))
            c.execute("UPDATE p33_processing_issues SET state='pending',revision=revision+1 WHERE state='running'")

    def resolve_catalogue_stage(self,stage,checksum):
        with connect(self.target) as c,c.transaction():
            rows=c.execute("SELECT id FROM p33_processing_issues WHERE stage=%s AND document_id IS NULL AND state='pending' FOR UPDATE",(stage,)).fetchall()
            for row in rows:
                request=identity('verified-index',row['id'],checksum)[:32]
                c.execute('''INSERT INTO p33_processing_attempts(request_id,issue_id,action,status,started_at,ended_at,result_json)
                    VALUES(%s,%s,'verified_by_index','complete',%s,%s,%s) ON CONFLICT DO NOTHING''',
                    (request,row['id'],now(),now(),json.dumps({'current_index_verified':True,'source_checksum':checksum})))
                c.execute("UPDATE p33_processing_issues SET state='resolved',resolved_at=%s,revision=revision+1 WHERE id=%s",(now(),row['id']))
