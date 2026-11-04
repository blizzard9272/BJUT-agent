"""Versioned notification assets; originals and derived evidence have separate identities."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json
import re
from uuid import uuid4

from persistence.postgres_store import engine_for
from security.data_domains import policy
from documents.asset_policy import MAX_ORIGINAL_BYTES

SCHEMA_VERSION=2


def encode(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


def available(target):
    from persistence.postgres_store import is_postgres
    import os
    if not isinstance(target,(str,os.PathLike)):return False
    if not is_postgres(target) or not Path(target).is_file():return False
    with engine_for(str(target)).connect() as c:
        exists=c.exec_driver_sql("SELECT to_regclass('public.p33_asset_schema')").scalar()
        return bool(exists and c.exec_driver_sql('SELECT version FROM p33_asset_schema WHERE singleton=1').scalar()==SCHEMA_VERSION)


def upgrade(target):
    scope=policy(target) or {}
    if scope.get('data_domain')!='internal_personal' or scope.get('external_allowed'):
        raise ValueError('asset_personal_scope_required')
    with engine_for(str(target)).begin() as c:
        c.exec_driver_sql('SELECT pg_advisory_xact_lock(6806301001)')
        c.exec_driver_sql('CREATE TABLE IF NOT EXISTS p33_asset_schema(singleton INTEGER PRIMARY KEY CHECK(singleton=1),version INTEGER NOT NULL)')
        version=c.exec_driver_sql('SELECT version FROM p33_asset_schema WHERE singleton=1').scalar()
        if version is not None:
            if version==1:
                c.exec_driver_sql('ALTER TABLE p33_asset_versions ADD COLUMN parent_status_revision INTEGER NOT NULL DEFAULT 0')
                c.exec_driver_sql('UPDATE p33_asset_schema SET version=%s WHERE singleton=1',(SCHEMA_VERSION,))
                return
            if version!=SCHEMA_VERSION:raise ValueError('asset_schema_mismatch')
            return
        c.exec_driver_sql('''CREATE TABLE p33_assets(
            id TEXT PRIMARY KEY,parent_document_id INTEGER NOT NULL REFERENCES documents(id),
            slot_key TEXT NOT NULL,original_name TEXT NOT NULL,source_url TEXT,kind TEXT NOT NULL,
            parent_fingerprint TEXT NOT NULL,current_version TEXT,status TEXT NOT NULL,
            error_code TEXT,destination_json TEXT NOT NULL DEFAULT '{}',
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(parent_document_id,slot_key))''')
        c.exec_driver_sql('''CREATE TABLE p33_asset_versions(
            id TEXT PRIMARY KEY,asset_id TEXT NOT NULL REFERENCES p33_assets(id),
            original_name TEXT NOT NULL,original_sha256 TEXT NOT NULL,original_size INTEGER NOT NULL,
            raw_path TEXT NOT NULL,parent_fingerprint TEXT NOT NULL,parent_status_revision INTEGER NOT NULL DEFAULT 0,parser_version TEXT NOT NULL,
            manifest_json TEXT,manifest_sha256 TEXT,child_document_id INTEGER UNIQUE REFERENCES documents(id),
            index_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL,error_code TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
        c.exec_driver_sql('''CREATE TABLE p33_asset_jobs(
            id TEXT PRIMARY KEY,asset_id TEXT NOT NULL REFERENCES p33_assets(id),version_id TEXT,
            operation TEXT NOT NULL,status TEXT NOT NULL,error_code TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,ended_at TIMESTAMPTZ)''')
        c.exec_driver_sql('CREATE INDEX p33_assets_parent ON p33_assets(parent_document_id)')
        c.exec_driver_sql('CREATE INDEX p33_asset_versions_asset ON p33_asset_versions(asset_id,created_at)')
        c.exec_driver_sql('INSERT INTO p33_asset_schema VALUES(1,%s)',(SCHEMA_VERSION,))


def checked_id(value):
    if not isinstance(value,str) or not re.fullmatch(r'[a-f0-9]{32}',value):raise ValueError('asset_id_invalid')
    return value


def root(target):
    directory=Path(target).resolve().parent/'assets'
    if directory.is_symlink():raise ValueError('asset_storage_invalid')
    return directory


def path_for(target,asset_id,version_id,relative):
    checked_id(asset_id);checked_id(version_id)
    if not re.fullmatch(r'[a-zA-Z0-9_./-]{1,160}',relative) or '..' in Path(relative).parts:
        raise ValueError('asset_path_invalid')
    base=root(target)/asset_id/version_id
    path=base/relative
    if path.is_symlink() or not path.resolve().is_relative_to(base.resolve()) or not base.resolve().is_relative_to(root(target).resolve()):
        raise ValueError('asset_path_invalid')
    return path


def parent(target,document_id):
    from persistence.storage import get_document
    row=get_document(target,document_id)
    if not row or not row.get('enabled') or row.get('source_kind')!='web':
        raise ValueError('asset_parent_unavailable')
    scope=policy(target) or {}
    if scope.get('data_domain')!='internal_personal' or scope.get('external_allowed'):
        raise ValueError('asset_personal_scope_required')
    with engine_for(str(target)).connect() as c:
        row['status_revision']=c.exec_driver_sql('SELECT revision FROM document_status_state WHERE document_id=%s',(document_id,)).scalar() or 0
    return row


def get(target,asset_id):
    checked_id(asset_id)
    with engine_for(str(target)).connect() as c:
        row=c.exec_driver_sql('SELECT * FROM p33_assets WHERE id=%s',(asset_id,)).mappings().first()
        return dict(row) if row else None


def versions(target,asset_id):
    with engine_for(str(target)).connect() as c:
        return [dict(row) for row in c.exec_driver_sql('SELECT * FROM p33_asset_versions WHERE asset_id=%s ORDER BY created_at DESC',(checked_id(asset_id),)).mappings()]


def current(target,asset_id):
    asset=get(target,asset_id)
    if not asset:raise ValueError('asset_not_found')
    p=parent(target,asset['parent_document_id'])
    if p['content_fingerprint']!=asset['parent_fingerprint']:raise ValueError('asset_parent_changed')
    with engine_for(str(target)).connect() as c:
        row=c.exec_driver_sql('SELECT * FROM p33_asset_versions WHERE id=%s AND asset_id=%s',(asset['current_version'],asset['id'])).mappings().first()
    if not row:raise ValueError('asset_original_unavailable')
    row=dict(row)
    if row['parent_fingerprint']!=p['content_fingerprint']:raise ValueError('asset_parent_changed')
    if row['parent_status_revision']!=p['status_revision']:raise ValueError('asset_parent_changed')
    return asset,row,p


def read_raw(target,asset,version):
    path=path_for(target,asset['id'],version['id'],version['raw_path'])
    with path.open('rb') as stream:raw=stream.read(MAX_ORIGINAL_BYTES+1)
    if len(raw)!=version['original_size'] or sha256(raw).hexdigest()!=version['original_sha256']:
        raise ValueError('asset_original_changed')
    return raw


def manifest(version):
    if not version.get('manifest_json'):raise ValueError('asset_not_parsed')
    value=json.loads(version['manifest_json'])
    if digest(value)!=version['manifest_sha256']:raise ValueError('asset_manifest_changed')
    return value


def list_parent(target,document_id):
    parent(target,document_id)
    with engine_for(str(target)).connect() as c:
        return [dict(row) for row in c.exec_driver_sql('''SELECT a.*,v.original_sha256,v.original_size,
            v.child_document_id,v.manifest_json,v.manifest_sha256,v.index_json,v.status AS parse_status,
            v.parent_fingerprint AS version_parent_fingerprint,v.parent_status_revision
            FROM p33_assets a LEFT JOIN p33_asset_versions v ON v.id=a.current_version
            WHERE a.parent_document_id=%s ORDER BY a.created_at,a.id''',(document_id,)).mappings()]


def register(target,document_id,name,kind,*,source_url=None,slot=None):
    p=parent(target,document_id);key=slot or uuid4().hex;asset_id=uuid4().hex
    with engine_for(str(target)).begin() as c:
        existing=c.exec_driver_sql('SELECT * FROM p33_assets WHERE parent_document_id=%s AND slot_key=%s FOR UPDATE',(document_id,key)).mappings().first()
        if existing:
            if existing['parent_fingerprint']!=p['content_fingerprint']:
                c.exec_driver_sql("UPDATE p33_assets SET parent_fingerprint=%s,status='discovered',updated_at=CURRENT_TIMESTAMP WHERE id=%s",(p['content_fingerprint'],existing['id']))
            return dict(existing)
        c.exec_driver_sql('''INSERT INTO p33_assets(id,parent_document_id,slot_key,original_name,source_url,kind,parent_fingerprint,status)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(parent_document_id,slot_key) DO NOTHING''',
            (asset_id,document_id,key,name,source_url,kind,p['content_fingerprint'],'discovered'))
        asset_id=c.exec_driver_sql('SELECT id FROM p33_assets WHERE parent_document_id=%s AND slot_key=%s',(document_id,key)).scalar_one()
    return get(target,asset_id)


def begin_version(target,asset_id,name,raw,parser_version,expected_parent=None):
    asset=get(target,asset_id)
    if not asset:raise ValueError('asset_not_found')
    p=parent(target,asset['parent_document_id']);raw_digest=sha256(raw).hexdigest()
    if expected_parent is not None and expected_parent!=p['content_fingerprint']:raise ValueError('asset_parent_changed')
    existing=versions(target,asset_id)
    if existing and existing[0]['id']==asset['current_version'] and existing[0]['original_sha256']==raw_digest and existing[0]['parser_version']==parser_version and existing[0]['parent_fingerprint']==p['content_fingerprint'] and existing[0]['parent_status_revision']==p['status_revision'] and existing[0]['status'] in {'ready','partial','original_only','queued','running','indexing'}:
        with engine_for(str(target)).connect() as c:
            pending=c.exec_driver_sql("SELECT id FROM p33_asset_jobs WHERE version_id=%s AND status IN ('queued','running','indexing') ORDER BY created_at DESC LIMIT 1",(existing[0]['id'],)).scalar()
        return existing[0],pending
    version_id=uuid4().hex;job_id=uuid4().hex;suffix=Path(name).suffix.lower()
    relative='original'+suffix
    path=path_for(target,asset_id,version_id,relative);path.parent.mkdir(parents=True,exist_ok=False)
    with path.open('xb') as stream:
        stream.write(raw);stream.flush()
        import os
        os.fsync(stream.fileno())
    with engine_for(str(target)).begin() as c:
        # Parent and current-version checks are in the same commit as old evidence retirement.
        row=c.exec_driver_sql('SELECT content_fingerprint,enabled FROM documents WHERE id=%s FOR UPDATE',(p['id'],)).mappings().one()
        revision=c.exec_driver_sql('SELECT revision FROM document_status_state WHERE document_id=%s',(p['id'],)).scalar() or 0
        if not row['enabled'] or row['content_fingerprint']!=p['content_fingerprint'] or revision!=p['status_revision']:raise ValueError('asset_parent_changed')
        locked=c.exec_driver_sql('SELECT current_version FROM p33_assets WHERE id=%s FOR UPDATE',(asset_id,)).scalar()
        if locked!=asset['current_version']:raise ValueError('asset_version_changed')
        c.exec_driver_sql('''UPDATE documents SET enabled=0 WHERE id IN
            (SELECT child_document_id FROM p33_asset_versions WHERE asset_id=%s AND child_document_id IS NOT NULL)''',(asset_id,))
        c.exec_driver_sql('''INSERT INTO p33_asset_versions(id,asset_id,original_name,original_sha256,original_size,
            raw_path,parent_fingerprint,parent_status_revision,parser_version,status) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'queued')''',
            (version_id,asset_id,name,raw_digest,len(raw),relative,p['content_fingerprint'],p['status_revision'],parser_version))
        c.exec_driver_sql('''UPDATE p33_assets SET current_version=%s,original_name=%s,parent_fingerprint=%s,
            status='queued',error_code=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=%s''',
            (version_id,name,p['content_fingerprint'],asset_id))
        c.exec_driver_sql("INSERT INTO p33_asset_jobs(id,asset_id,version_id,operation,status) VALUES(%s,%s,%s,'parse','queued')",(job_id,asset_id,version_id))
    return {'id':version_id,'asset_id':asset_id,'raw_path':relative,'original_sha256':raw_digest},job_id


def job(target,job_id):
    with engine_for(str(target)).connect() as c:
        row=c.exec_driver_sql('SELECT * FROM p33_asset_jobs WHERE id=%s',(checked_id(job_id),)).mappings().first()
        return dict(row) if row else None


def state(target,asset_id,version_id,job_id,status,error=None):
    with engine_for(str(target)).begin() as c:
        c.exec_driver_sql('UPDATE p33_asset_versions SET status=%s,error_code=%s WHERE id=%s',(status,error,version_id))
        c.exec_driver_sql("UPDATE p33_asset_jobs SET status=%s,error_code=%s,ended_at=CASE WHEN %s IN ('queued','running','indexing') THEN NULL ELSE CURRENT_TIMESTAMP END WHERE id=%s",(status,error,status,job_id))
        c.exec_driver_sql('''UPDATE p33_assets SET status=%s,error_code=%s,updated_at=CURRENT_TIMESTAMP
            WHERE id=%s AND current_version=%s''',(status,error,asset_id,version_id))


def publish(target,asset_id,version_id,job_id,parsed):
    if parsed.get('status')=='original_only' and (parsed.get('body') or parsed.get('blocks') or parsed.get('artifacts')):
        raise ValueError('asset_unread_evidence_rejected')
    from documents.file_documents import file_fingerprint
    from ingestion.file_import import write_original
    asset,version,p=current(target,asset_id)
    if version['id']!=version_id:raise ValueError('asset_version_changed')
    read_raw(target,asset,version)
    if parsed['original_sha256']!=version['original_sha256']:raise ValueError('asset_original_changed')
    body=parsed['body'];derived=None
    if body:
        raw=body.encode('utf-8')
        derived={'source_kind':'file','url':None,'published_at':None,'title':(p['title'][:125]+' · '+asset['original_name'][:65])[:200],
                 'body':body,'file_name':'附件解析正文.md','file_path':uuid4().hex+'.md',
                 'file_sha256':sha256(raw).hexdigest(),'file_size':len(raw)}
        derived['content_fingerprint']=file_fingerprint(derived)
        write_original(derived,raw,Path(target))
    with engine_for(str(target)).begin() as c:
        current_version=c.exec_driver_sql('SELECT current_version FROM p33_assets WHERE id=%s FOR UPDATE',(asset_id,)).scalar()
        current_parent=c.exec_driver_sql('SELECT content_fingerprint,enabled FROM documents WHERE id=%s FOR UPDATE',(p['id'],)).mappings().one()
        revision=c.exec_driver_sql('SELECT revision FROM document_status_state WHERE document_id=%s',(p['id'],)).scalar() or 0
        if current_version!=version_id or not current_parent['enabled'] or current_parent['content_fingerprint']!=version['parent_fingerprint'] or revision!=version['parent_status_revision']:
            raise ValueError('asset_version_changed')
        child_id=None
        if derived:
            child_id=c.exec_driver_sql('''INSERT INTO documents(title,body,source_kind,url,published_at,collected_at,
                content_fingerprint,enabled,file_name,file_path,file_sha256,file_size,pages_json)
                VALUES(%s,%s,'file',NULL,NULL,%s,%s,1,%s,%s,%s,%s,NULL) RETURNING id''',
                (derived['title'],body,datetime.now(timezone.utc).isoformat(),derived['content_fingerprint'],derived['file_name'],derived['file_path'],derived['file_sha256'],derived['file_size'])).scalar_one()
        c.exec_driver_sql('''UPDATE p33_asset_versions SET manifest_json=%s,manifest_sha256=%s,child_document_id=%s,
            status=%s,error_code=NULL WHERE id=%s''',(encode(parsed),digest(parsed),child_id,parsed['status'],version_id))
        c.exec_driver_sql('UPDATE p33_asset_jobs SET status=%s,ended_at=CURRENT_TIMESTAMP WHERE id=%s',(parsed['status'],job_id))
        c.exec_driver_sql('UPDATE p33_assets SET status=%s,error_code=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=%s AND current_version=%s',
                         (parsed['status'],asset_id,version_id))
    return child_id


def child_version(target,document_id):
    if not available(target):return None
    with engine_for(str(target)).connect() as c:
        row=c.exec_driver_sql('''SELECT v.*,a.parent_document_id,a.current_version,a.original_name AS asset_name
            FROM p33_asset_versions v JOIN p33_assets a ON a.id=v.asset_id WHERE v.child_document_id=%s''',(document_id,)).mappings().first()
    return dict(row) if row else None


def validate_child(target,document_id):
    version=child_version(target,document_id)
    if not version:return None
    if version['current_version']!=version['id'] or version['status'] not in {'ready','partial'}:
        raise ValueError('asset_version_changed')
    asset,active,p=current(target,version['asset_id'])
    if active['id']!=version['id']:raise ValueError('asset_version_changed')
    read_raw(target,asset,active);parsed=manifest(active)
    from persistence.storage import get_document
    child=get_document(target,document_id)
    body=parsed['body'];expected=sha256(body.encode('utf-8')).hexdigest()
    if not child or not child.get('enabled') or child.get('body')!=body or child.get('file_sha256')!=expected:
        raise ValueError('asset_derived_changed')
    return version


def related_ids(target,parent_ids):
    if not parent_ids or not available(target):return []
    with engine_for(str(target)).connect() as c:
        rows=c.exec_driver_sql('''SELECT v.child_document_id FROM p33_assets a
            JOIN p33_asset_versions v ON v.id=a.current_version
            WHERE a.parent_document_id=ANY(%s) AND v.status IN ('ready','partial') AND v.child_document_id IS NOT NULL''',(list(parent_ids),)).scalars().all()
    result=[]
    for did in rows:
        try:validate_child(target,did);result.append(did)
        except ValueError:pass
    return result


def requested_ids(target,query):
    """An explicitly named current attachment is a bounded read scope."""
    if not available(target):return []
    with engine_for(str(target)).connect() as c:
        rows=c.exec_driver_sql('''SELECT a.original_name,v.child_document_id,p.title AS parent_title FROM p33_assets a
            JOIN p33_asset_versions v ON v.id=a.current_version
            JOIN documents p ON p.id=a.parent_document_id
            WHERE v.status IN ('ready','partial') AND v.child_document_id IS NOT NULL''').mappings().all()
    named={row['original_name'] for row in rows if re.search(re.escape(row['original_name'])+r'(?![A-Za-z0-9.])',query,re.I)}
    # Inline images have ordinary repeated names across notices. An explicitly
    # named parent disambiguates that name without silently choosing a notice.
    parents={row['parent_title'] for row in rows if row['parent_title'] in query}
    if len(parents)==1:
        rows=[row for row in rows if row['parent_title'] in parents]
    # Names reused by different notices remain ambiguous; do not choose silently.
    if not named or any(sum(row['original_name']==name for row in rows)>1 for name in named):return []
    return [row['child_document_id'] for row in rows if row['original_name'] in named]


def filter_documents(target,documents):
    if not available(target):return documents
    with engine_for(str(target)).connect() as c:
        rows=c.exec_driver_sql('''SELECT v.child_document_id,v.id,v.status,v.parent_fingerprint,v.parent_status_revision,
            a.current_version,a.parent_document_id FROM p33_asset_versions v JOIN p33_assets a ON a.id=v.asset_id
            WHERE v.child_document_id IS NOT NULL''').mappings().all()
    forbidden=set()
    for row in rows:
        p=documents.get(row['parent_document_id'])
        if row['id']!=row['current_version'] or row['status'] not in {'ready','partial'} or not p or not p.get('enabled') or p['content_fingerprint']!=row['parent_fingerprint'] or p.get('status_revision',0)!=row['parent_status_revision']:
            forbidden.add(row['child_document_id'])
    return {did:document for did,document in documents.items() if did not in forbidden}


def source_info(target,document_id,excerpt=''):
    version=validate_child(target,document_id)
    if not version:return None
    asset,active,p=current(target,version['asset_id']);parsed=manifest(active)
    if active['id']!=version['id']:raise ValueError('asset_version_changed')
    blocks=parsed['blocks'];ids=set(re.findall(r'\bb\d{4}\b',excerpt))
    selected=[block for block in blocks if block['id'] in ids and block.get('trusted')]
    if not selected:
        selected=sorted((block for block in blocks if block.get('trusted')),key=lambda block:len(set(block['text'])&set(excerpt)),reverse=True)[:1]
    positions=[];media=[];seen=set()
    for block in selected[:12]:
        link=f'/api/p33/assets/{asset["id"]}/blocks/{block["id"]}?version_id={active["id"]}'
        positions.append({'block_id':block['id'],'locator':block['locator'],'url':link})
        if block.get('preview') and block['preview'] not in seen:
            seen.add(block['preview']);media.append({'block_id':block['id'],'locator':block['locator'],
                'url':f'/api/p33/assets/{asset["id"]}/preview/{block["id"]}?version_id={active["id"]}',
                'bbox':block.get('bbox'),'image_size':block.get('image_size')})
    return {'asset_id':asset['id'],'version_id':active['id'],'parent_document_id':p['id'],
            'parent_title':p['title'],'original_name':active['original_name'],'original_sha256':active['original_sha256'],
            'parent_status_revision':p['status_revision'],
            'status':active['status'],'download_url':f'/api/p33/assets/{asset["id"]}/original?version_id={active["id"]}',
            'detail_url':f'#materials/{p["id"]}?asset={asset["id"]}',
            'positions':positions,'media':media[:3],'warnings':parsed['warnings']}
