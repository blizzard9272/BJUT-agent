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
from documents.asset_policy import MAX_ORIGINAL_BYTES, MAX_MEDIA_IMAGE_BYTES

SCHEMA_VERSION=3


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
                c.exec_driver_sql('ALTER TABLE p33_asset_versions ADD COLUMN IF NOT EXISTS parent_status_revision INTEGER NOT NULL DEFAULT 0')
                version=2
            if version==2:
                _upgrade_v2_to_v3(c)
                c.exec_driver_sql('UPDATE p33_asset_schema SET version=%s WHERE singleton=1',(SCHEMA_VERSION,))
                return
            if version!=SCHEMA_VERSION:raise ValueError('asset_schema_mismatch')
            return
        c.exec_driver_sql('''CREATE TABLE p33_assets(
            id TEXT PRIMARY KEY,parent_document_id INTEGER NOT NULL REFERENCES documents(id),
            slot_key TEXT NOT NULL,original_name TEXT NOT NULL,source_url TEXT,kind TEXT NOT NULL,
            parent_fingerprint TEXT NOT NULL,current_version TEXT,status TEXT NOT NULL,
            error_code TEXT,destination_json TEXT NOT NULL DEFAULT '{}',
            asset_role TEXT NOT NULL DEFAULT 'attachment',
            display_order INTEGER NOT NULL DEFAULT 0,
            anchor_json TEXT NOT NULL DEFAULT '{}',
            manual_description TEXT NOT NULL DEFAULT '',
            review_status TEXT NOT NULL DEFAULT 'not_applicable',
            suspected_text_image BOOLEAN NOT NULL DEFAULT false,
            ocr_status TEXT NOT NULL DEFAULT 'none',
            deleted_at TIMESTAMPTZ,
            reviewed_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(parent_document_id,slot_key))''')
        c.exec_driver_sql('''CREATE TABLE p33_asset_versions(
            id TEXT PRIMARY KEY,asset_id TEXT NOT NULL REFERENCES p33_assets(id),
            original_name TEXT NOT NULL,original_sha256 TEXT NOT NULL,original_size INTEGER NOT NULL,
            raw_path TEXT NOT NULL,parent_fingerprint TEXT NOT NULL,parent_status_revision INTEGER NOT NULL DEFAULT 0,parser_version TEXT NOT NULL,
            manifest_json TEXT,manifest_sha256 TEXT,child_document_id INTEGER UNIQUE REFERENCES documents(id),
            index_json TEXT NOT NULL DEFAULT '{}',
            thumb_path TEXT,thumb_sha256 TEXT,thumb_mime TEXT,image_width INTEGER,image_height INTEGER,
            status TEXT NOT NULL,error_code TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
        c.exec_driver_sql('''CREATE TABLE p33_asset_jobs(
            id TEXT PRIMARY KEY,asset_id TEXT NOT NULL REFERENCES p33_assets(id),version_id TEXT,
            operation TEXT NOT NULL,status TEXT NOT NULL,error_code TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,ended_at TIMESTAMPTZ)''')
        _create_v3_blacklist_and_indexes(c)
        c.exec_driver_sql('CREATE INDEX p33_assets_parent ON p33_assets(parent_document_id)')
        c.exec_driver_sql('CREATE INDEX p33_asset_versions_asset ON p33_asset_versions(asset_id,created_at)')
        c.exec_driver_sql('INSERT INTO p33_asset_schema VALUES(1,%s)',(SCHEMA_VERSION,))


def _create_v3_blacklist_and_indexes(c):
    c.exec_driver_sql('''CREATE TABLE IF NOT EXISTS p33_media_blacklist(
        sha256 TEXT PRIMARY KEY CHECK (sha256 ~ '^[a-f0-9]{64}$'),
        reason TEXT NOT NULL DEFAULT 'duplicate_junk',
        original_name TEXT,
        sample_document_id INTEGER,
        sample_asset_id TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    c.exec_driver_sql('CREATE INDEX IF NOT EXISTS p33_assets_role_review ON p33_assets(parent_document_id, asset_role, review_status)')


def _upgrade_v2_to_v3(c):
    for stmt in (
        "ALTER TABLE p33_assets ADD COLUMN IF NOT EXISTS asset_role TEXT NOT NULL DEFAULT 'attachment'",
        'ALTER TABLE p33_assets ADD COLUMN IF NOT EXISTS display_order INTEGER NOT NULL DEFAULT 0',
        "ALTER TABLE p33_assets ADD COLUMN IF NOT EXISTS anchor_json TEXT NOT NULL DEFAULT '{}'",
        "ALTER TABLE p33_assets ADD COLUMN IF NOT EXISTS manual_description TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE p33_assets ADD COLUMN IF NOT EXISTS review_status TEXT NOT NULL DEFAULT 'not_applicable'",
        'ALTER TABLE p33_assets ADD COLUMN IF NOT EXISTS suspected_text_image BOOLEAN NOT NULL DEFAULT false',
        "ALTER TABLE p33_assets ADD COLUMN IF NOT EXISTS ocr_status TEXT NOT NULL DEFAULT 'none'",
        'ALTER TABLE p33_assets ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ',
        'ALTER TABLE p33_assets ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ',
        'ALTER TABLE p33_asset_versions ADD COLUMN IF NOT EXISTS thumb_path TEXT',
        'ALTER TABLE p33_asset_versions ADD COLUMN IF NOT EXISTS thumb_sha256 TEXT',
        'ALTER TABLE p33_asset_versions ADD COLUMN IF NOT EXISTS thumb_mime TEXT',
        'ALTER TABLE p33_asset_versions ADD COLUMN IF NOT EXISTS image_width INTEGER',
        'ALTER TABLE p33_asset_versions ADD COLUMN IF NOT EXISTS image_height INTEGER',
    ):
        c.exec_driver_sql(stmt)
    _create_v3_blacklist_and_indexes(c)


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
            v.parent_fingerprint AS version_parent_fingerprint,v.parent_status_revision,
            v.thumb_path,v.thumb_sha256,v.thumb_mime,v.image_width,v.image_height
            FROM p33_assets a LEFT JOIN p33_asset_versions v ON v.id=a.current_version
            WHERE a.parent_document_id=%s ORDER BY a.display_order,a.created_at,a.id''',(document_id,)).mappings()]


def get_by_slot(target,document_id,slot_key):
    with engine_for(str(target)).connect() as c:
        row=c.exec_driver_sql('SELECT * FROM p33_assets WHERE parent_document_id=%s AND slot_key=%s',(document_id,slot_key)).mappings().first()
        return dict(row) if row else None


def register(target,document_id,name,kind,*,source_url=None,slot=None,asset_role='attachment',display_order=0,anchor=None,review_status=None,suspected_text_image=False):
    p=parent(target,document_id);key=slot or uuid4().hex;asset_id=uuid4().hex
    resolved_review=review_status if review_status is not None else ('pending' if asset_role=='article_media' else 'not_applicable')
    anchor_text=encode(anchor) if anchor is not None else '{}'
    with engine_for(str(target)).begin() as c:
        existing=c.exec_driver_sql('SELECT * FROM p33_assets WHERE parent_document_id=%s AND slot_key=%s FOR UPDATE',(document_id,key)).mappings().first()
        if existing:
            if existing['status']=='deleted' or existing.get('review_status')=='deleted':
                return dict(existing)
            existing_anchor=json.loads(existing.get('anchor_json') or '{}')
            keep_manual=bool(existing_anchor.get('manual_override'))
            if existing['parent_fingerprint']!=p['content_fingerprint']:
                if asset_role=='article_media' and anchor is not None and not keep_manual:
                    c.exec_driver_sql("UPDATE p33_assets SET parent_fingerprint=%s,status='discovered',display_order=%s,anchor_json=%s,updated_at=CURRENT_TIMESTAMP WHERE id=%s",
                        (p['content_fingerprint'],int(display_order or 0),anchor_text,existing['id']))
                else:
                    c.exec_driver_sql("UPDATE p33_assets SET parent_fingerprint=%s,status='discovered',updated_at=CURRENT_TIMESTAMP WHERE id=%s",(p['content_fingerprint'],existing['id']))
            elif asset_role=='article_media' and anchor is not None and not keep_manual:
                c.exec_driver_sql('UPDATE p33_assets SET display_order=%s,anchor_json=%s,updated_at=CURRENT_TIMESTAMP WHERE id=%s',
                    (int(display_order or 0),anchor_text,existing['id']))
            row=c.exec_driver_sql('SELECT * FROM p33_assets WHERE id=%s',(existing['id'],)).mappings().first()
            return dict(row) if row else dict(existing)
        c.exec_driver_sql('''INSERT INTO p33_assets(id,parent_document_id,slot_key,original_name,source_url,kind,parent_fingerprint,status,asset_role,display_order,anchor_json,review_status,suspected_text_image)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(parent_document_id,slot_key) DO NOTHING''',
            (asset_id,document_id,key,name,source_url,kind,p['content_fingerprint'],'discovered',asset_role,int(display_order or 0),anchor_text,resolved_review,bool(suspected_text_image)))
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
        c.exec_driver_sql("UPDATE p33_asset_jobs SET status=%s,error_code=%s,ended_at=CASE WHEN %s IN ('queued','running','indexing') THEN NULL ELSE CURRENT_TIMESTAMP END WHERE id=%s",(status,error,status,job_id))
        info=c.exec_driver_sql('''SELECT a.asset_role,v.thumb_path,v.child_document_id
            FROM p33_assets a JOIN p33_asset_versions v ON v.id=a.current_version
            WHERE a.id=%s AND v.id=%s''',(asset_id,version_id)).mappings().first()
        if info and info['asset_role']=='article_media' and info['thumb_path']:
            keep_ready=status in {'ready','partial'} and bool(info['child_document_id'])
            next_status=status if keep_ready else 'media_ready'
            c.exec_driver_sql('UPDATE p33_asset_versions SET status=%s,error_code=%s WHERE id=%s',(next_status,error,version_id))
            c.exec_driver_sql('''UPDATE p33_assets SET status=%s,ocr_status=%s,error_code=%s,updated_at=CURRENT_TIMESTAMP
                WHERE id=%s AND current_version=%s''',(next_status,status,error,asset_id,version_id))
        else:
            c.exec_driver_sql('UPDATE p33_asset_versions SET status=%s,error_code=%s WHERE id=%s',(status,error,version_id))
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
    is_media=asset.get('asset_role')=='article_media' and bool(version.get('thumb_path'))
    with engine_for(str(target)).begin() as c:
        current_version=c.exec_driver_sql('SELECT current_version FROM p33_assets WHERE id=%s FOR UPDATE',(asset_id,)).scalar()
        current_parent=c.exec_driver_sql('SELECT content_fingerprint,enabled FROM documents WHERE id=%s FOR UPDATE',(p['id'],)).mappings().one()
        revision=c.exec_driver_sql('SELECT revision FROM document_status_state WHERE document_id=%s',(p['id'],)).scalar() or 0
        if current_version!=version_id or not current_parent['enabled'] or current_parent['content_fingerprint']!=version['parent_fingerprint'] or revision!=version['parent_status_revision']:
            raise ValueError('asset_version_changed')
        if is_media:
            c.exec_driver_sql('''UPDATE documents SET enabled=0 WHERE id IN
                (SELECT child_document_id FROM p33_asset_versions WHERE asset_id=%s AND child_document_id IS NOT NULL)''',(asset_id,))
        child_id=None
        if derived:
            child_id=c.exec_driver_sql('''INSERT INTO documents(title,body,source_kind,url,published_at,collected_at,
                content_fingerprint,enabled,file_name,file_path,file_sha256,file_size,pages_json)
                VALUES(%s,%s,'file',NULL,NULL,%s,%s,1,%s,%s,%s,%s,NULL) RETURNING id''',
                (derived['title'],body,datetime.now(timezone.utc).isoformat(),derived['content_fingerprint'],derived['file_name'],derived['file_path'],derived['file_sha256'],derived['file_size'])).scalar_one()
        next_status=parsed['status'] if (not is_media or child_id is not None) else 'media_ready'
        c.exec_driver_sql('''UPDATE p33_asset_versions SET manifest_json=%s,manifest_sha256=%s,child_document_id=%s,
            status=%s,error_code=NULL WHERE id=%s''',(encode(parsed),digest(parsed),child_id,next_status,version_id))
        c.exec_driver_sql('UPDATE p33_asset_jobs SET status=%s,ended_at=CURRENT_TIMESTAMP WHERE id=%s',(parsed['status'],job_id))
        if is_media:
            c.exec_driver_sql('''UPDATE p33_assets SET status=%s,ocr_status=%s,error_code=NULL,updated_at=CURRENT_TIMESTAMP
                WHERE id=%s AND current_version=%s''',(next_status,parsed['status'],asset_id,version_id))
        else:
            c.exec_driver_sql('UPDATE p33_assets SET status=%s,error_code=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=%s AND current_version=%s',
                             (next_status,asset_id,version_id))
    return child_id


def child_version(target,document_id):
    if not available(target):return None
    with engine_for(str(target)).connect() as c:
        row=c.exec_driver_sql('''SELECT v.*,a.parent_document_id,a.current_version,a.original_name AS asset_name
            FROM p33_asset_versions v JOIN p33_assets a ON a.id=v.asset_id WHERE v.child_document_id=%s''',(document_id,)).mappings().first()
    return dict(row) if row else None


def child_document_ids(target):
    """Current chart of attachment-derived documents, resolved without per-row policy loads."""
    if not available(target):return set()
    with engine_for(str(target)).connect() as c:
        rows=c.exec_driver_sql('SELECT child_document_id FROM p33_asset_versions WHERE child_document_id IS NOT NULL').scalars().all()
    return set(rows)


def validated_child_ids(target, documents, *, verify_originals=True):
    """Validate a library snapshot without querying the database per attachment.

    Keep the original/manifest/body checks used by validate_child; evidence reads
    still use validate_child again against the current version.
    """
    if not available(target):
        return set(), set()
    scope = policy(target) or {}
    with engine_for(str(target)).connect() as c:
        rows = c.exec_driver_sql('''SELECT v.*, a.parent_document_id,
            a.current_version, a.parent_fingerprint AS asset_parent_fingerprint,
            COALESCE(s.revision,0) AS current_parent_revision
            FROM p33_asset_versions v JOIN p33_assets a ON a.id=v.asset_id
            LEFT JOIN document_status_state s ON s.document_id=a.parent_document_id
            WHERE v.child_document_id IS NOT NULL''').mappings().all()
    children = {row['child_document_id'] for row in rows}
    valid = set()
    if scope.get('data_domain') != 'internal_personal' or scope.get('external_allowed'):
        return children, valid
    for row in rows:
        parent_row = documents.get(row['parent_document_id'])
        child = documents.get(row['child_document_id'])
        if (row['id'] != row['current_version'] or row['status'] not in {'ready','partial'}
                or not parent_row or not parent_row.get('enabled')
                or parent_row.get('source_kind') != 'web'
                or parent_row['content_fingerprint'] != row['parent_fingerprint']
                or parent_row['content_fingerprint'] != row['asset_parent_fingerprint']
                or row['parent_status_revision'] != row['current_parent_revision']
                or not child or not child.get('enabled')):
            continue
        try:
            if verify_originals:
                read_raw(target, {'id': row['asset_id']}, row)
            body = manifest(row)['body']
            if child.get('body') == body and child.get('file_sha256') == sha256(body.encode('utf-8')).hexdigest():
                valid.add(child['id'])
        except (ValueError, OSError, KeyError, TypeError):
            continue
    return children, valid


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


def _checked_sha256(value):
    if not isinstance(value,str) or not re.fullmatch(r'[a-f0-9]{64}',value):
        raise ValueError('media_sha256_invalid')
    return value


def is_blacklisted(target,sha256_hex):
    if not available(target):return False
    digest_hex=_checked_sha256(sha256_hex)
    with engine_for(str(target)).connect() as c:
        return bool(c.exec_driver_sql('SELECT 1 FROM p33_media_blacklist WHERE sha256=%s',(digest_hex,)).scalar())


def blacklist_hashes(target):
    if not available(target):return []
    with engine_for(str(target)).connect() as c:
        return list(c.exec_driver_sql('SELECT sha256 FROM p33_media_blacklist ORDER BY created_at DESC').scalars().all())


def list_blacklist(target):
    if not available(target):return []
    with engine_for(str(target)).connect() as c:
        return [dict(row) for row in c.exec_driver_sql('SELECT sha256,reason,original_name,sample_document_id,sample_asset_id,created_at FROM p33_media_blacklist ORDER BY created_at DESC').mappings()]


def add_blacklist(target,sha256_hex,*,reason='duplicate_junk',original_name=None,sample_document_id=None,sample_asset_id=None):
    digest_hex=_checked_sha256(sha256_hex)
    with engine_for(str(target)).begin() as c:
        c.exec_driver_sql('''INSERT INTO p33_media_blacklist(sha256,reason,original_name,sample_document_id,sample_asset_id)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(sha256) DO NOTHING''',
            (digest_hex,str(reason or 'duplicate_junk')[:64],original_name[:180] if original_name else None,sample_document_id,sample_asset_id))
        row=c.exec_driver_sql('SELECT sha256,reason,original_name,sample_document_id,sample_asset_id,created_at FROM p33_media_blacklist WHERE sha256=%s',(digest_hex,)).mappings().one()
        return dict(row)


def remove_blacklist(target,sha256_hex):
    digest_hex=_checked_sha256(sha256_hex)
    with engine_for(str(target)).begin() as c:
        result=c.exec_driver_sql('DELETE FROM p33_media_blacklist WHERE sha256=%s',(digest_hex,))
        return result.rowcount>0


def save_media_version(target,asset_id,name,raw,thumb_raw,*,thumb_mime,width,height,expected_parent=None,suspected_text_image=False,anchor=None,display_order=None):
    import os
    asset=get(target,asset_id)
    if not asset:raise ValueError('asset_not_found')
    if asset['status']=='deleted' or asset.get('review_status')=='deleted':
        raise ValueError('asset_deleted')
    if not 0<len(raw)<=MAX_MEDIA_IMAGE_BYTES:raise ValueError('asset_size_limit')
    if not thumb_raw or thumb_mime not in {'image/webp','image/png'}:raise ValueError('asset_preview_unavailable')
    p=parent(target,asset['parent_document_id'])
    if expected_parent is not None and expected_parent!=p['content_fingerprint']:raise ValueError('asset_parent_changed')
    raw_digest=sha256(raw).hexdigest();thumb_digest=sha256(thumb_raw).hexdigest()
    existing=versions(target,asset_id)
    if (existing and existing[0]['id']==asset['current_version']
            and existing[0]['original_sha256']==raw_digest
            and existing[0].get('thumb_sha256')==thumb_digest
            and existing[0]['parent_fingerprint']==p['content_fingerprint']
            and existing[0]['parent_status_revision']==p['status_revision']
            and existing[0]['status'] in {'media_ready','ready','partial'}):
        return existing[0],True
    version_id=uuid4().hex
    suffix=Path(name).suffix.lower()
    if suffix not in {'.jpg','.jpeg','.png','.webp','.gif'}:
        raise ValueError('asset_format_unsupported')
    relative='original'+suffix
    thumb_ext='.webp' if thumb_mime=='image/webp' else '.png'
    thumb_rel='media/thumb'+thumb_ext
    raw_dest=path_for(target,asset_id,version_id,relative)
    thumb_dest=path_for(target,asset_id,version_id,thumb_rel)
    raw_dest.parent.mkdir(parents=True,exist_ok=False)
    thumb_dest.parent.mkdir(parents=True,exist_ok=False)
    for dest,data in ((raw_dest,raw),(thumb_dest,thumb_raw)):
        with dest.open('xb') as stream:
            stream.write(data);stream.flush()
            os.fsync(stream.fileno())
    existing_anchor=json.loads(asset.get('anchor_json') or '{}')
    keep_manual=bool(existing_anchor.get('manual_override'))
    next_anchor=encode(anchor) if (anchor is not None and not keep_manual) else asset.get('anchor_json') or '{}'
    next_order=int(display_order) if display_order is not None else int(asset.get('display_order') or 0)
    with engine_for(str(target)).begin() as c:
        row=c.exec_driver_sql('SELECT content_fingerprint,enabled FROM documents WHERE id=%s FOR UPDATE',(p['id'],)).mappings().one()
        revision=c.exec_driver_sql('SELECT revision FROM document_status_state WHERE document_id=%s',(p['id'],)).scalar() or 0
        if not row['enabled'] or row['content_fingerprint']!=p['content_fingerprint'] or revision!=p['status_revision']:raise ValueError('asset_parent_changed')
        locked=c.exec_driver_sql('SELECT current_version,status,review_status FROM p33_assets WHERE id=%s FOR UPDATE',(asset_id,)).mappings().one()
        if locked['status']=='deleted' or locked['review_status']=='deleted':raise ValueError('asset_deleted')
        if locked['current_version']!=asset['current_version']:raise ValueError('asset_version_changed')
        c.exec_driver_sql('''INSERT INTO p33_asset_versions(id,asset_id,original_name,original_sha256,original_size,
            raw_path,parent_fingerprint,parent_status_revision,parser_version,thumb_path,thumb_sha256,thumb_mime,image_width,image_height,status)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'p33-media-1',%s,%s,%s,%s,%s,'media_ready')''',
            (version_id,asset_id,name,raw_digest,len(raw),relative,p['content_fingerprint'],p['status_revision'],
             thumb_rel,thumb_digest,thumb_mime,int(width),int(height)))
        c.exec_driver_sql('''UPDATE p33_assets SET current_version=%s,original_name=%s,parent_fingerprint=%s,
            asset_role='article_media',status='media_ready',error_code=NULL,suspected_text_image=%s,
            anchor_json=%s,display_order=%s,updated_at=CURRENT_TIMESTAMP WHERE id=%s''',
            (version_id,name,p['content_fingerprint'],bool(suspected_text_image),next_anchor,next_order,asset_id))
    return {'id':version_id,'asset_id':asset_id,'raw_path':relative,'original_sha256':raw_digest,
            'thumb_path':thumb_rel,'thumb_sha256':thumb_digest,'thumb_mime':thumb_mime,
            'image_width':int(width),'image_height':int(height),'status':'media_ready'},False


def read_thumb(target,asset,version):
    thumb_rel=version.get('thumb_path')
    expected=version.get('thumb_sha256')
    if not thumb_rel or not expected:raise ValueError('asset_preview_unavailable')
    path=path_for(target,asset['id'],version['id'],thumb_rel)
    if not path.is_file():raise ValueError('asset_preview_unavailable')
    raw=path.read_bytes()
    if sha256(raw).hexdigest()!=expected:raise ValueError('asset_preview_changed')
    return raw,version.get('thumb_mime') or 'image/webp'


def list_article_media(target,document_id,*,include_deleted=False):
    parent(target,document_id)
    clause='' if include_deleted else " AND a.status!='deleted' AND a.review_status!='deleted'"
    with engine_for(str(target)).connect() as c:
        return [dict(row) for row in c.exec_driver_sql(f'''SELECT a.*,v.original_sha256,v.original_size,
            v.child_document_id,v.manifest_json,v.manifest_sha256,v.index_json,v.status AS parse_status,
            v.parent_fingerprint AS version_parent_fingerprint,v.parent_status_revision,
            v.thumb_path,v.thumb_sha256,v.thumb_mime,v.image_width,v.image_height
            FROM p33_assets a LEFT JOIN p33_asset_versions v ON v.id=a.current_version
            WHERE a.parent_document_id=%s AND a.asset_role='article_media'{clause}
            ORDER BY a.display_order,a.created_at,a.id''',(document_id,)).mappings()]


def media_review_summary_by_document(target):
    if not available(target):return {}
    with engine_for(str(target)).connect() as c:
        rows=c.exec_driver_sql('''SELECT parent_document_id,
            COUNT(*) AS media_total,
            COUNT(*) FILTER (WHERE review_status='pending') AS media_pending_count,
            COUNT(*) FILTER (WHERE suspected_text_image=true AND review_status!='deleted') AS media_suspected_text_count
            FROM p33_assets
            WHERE asset_role='article_media' AND status!='deleted' AND review_status!='deleted'
            GROUP BY parent_document_id''').mappings().all()
    return {int(row['parent_document_id']):{
        'media_total':int(row['media_total']),
        'media_pending_count':int(row['media_pending_count']),
        'media_suspected_text_count':int(row['media_suspected_text_count']),
    } for row in rows}


def begin_media_ocr(target,asset_id,expected_parent=None):
    asset,version,p=current(target,asset_id)
    if asset.get('asset_role')!='article_media':raise ValueError('asset_not_found')
    if asset['status']=='deleted' or asset.get('review_status')=='deleted':raise ValueError('asset_deleted')
    if expected_parent is not None and expected_parent!=p['content_fingerprint']:raise ValueError('asset_parent_changed')
    read_raw(target,asset,version)
    job_id=uuid4().hex
    with engine_for(str(target)).begin() as c:
        locked=c.exec_driver_sql('SELECT current_version,status,review_status FROM p33_assets WHERE id=%s FOR UPDATE',(asset_id,)).mappings().one()
        if locked['status']=='deleted' or locked['review_status']=='deleted':raise ValueError('asset_deleted')
        if locked['current_version']!=version['id']:raise ValueError('asset_version_changed')
        pending=c.exec_driver_sql("SELECT id FROM p33_asset_jobs WHERE version_id=%s AND status IN ('queued','running','indexing') ORDER BY created_at DESC LIMIT 1",(version['id'],)).scalar()
        if pending:
            return version,pending,True
        c.exec_driver_sql("INSERT INTO p33_asset_jobs(id,asset_id,version_id,operation,status) VALUES(%s,%s,%s,'ocr','queued')",(job_id,asset_id,version['id']))
        c.exec_driver_sql("UPDATE p33_assets SET ocr_status='queued',error_code=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=%s",(asset_id,))
    return version,job_id,False


def update_media_metadata(target,asset_id,*,expected_parent=None,anchor=None,manual_description=None,review_status=None):
    asset=get(target,asset_id)
    if not asset or asset.get('asset_role')!='article_media':raise ValueError('asset_not_found')
    if asset['status']=='deleted' or asset.get('review_status')=='deleted':raise ValueError('asset_deleted')
    p=parent(target,asset['parent_document_id'])
    if expected_parent is not None and expected_parent!=p['content_fingerprint']:raise ValueError('asset_parent_changed')
    if asset['parent_fingerprint']!=p['content_fingerprint']:raise ValueError('asset_parent_changed')
    old_anchor=asset.get('anchor_json') or '{}'
    old_desc=(asset.get('manual_description') or '').strip()
    next_anchor=encode(anchor) if anchor is not None else old_anchor
    next_desc=manual_description.strip() if manual_description is not None else old_desc
    next_review=review_status if review_status is not None else asset.get('review_status') or 'pending'
    if next_review not in {'pending','approved'}:raise ValueError('media_review_status_invalid')
    changed=(next_desc!=old_desc) or (bool(next_desc) and next_anchor!=old_anchor)
    with engine_for(str(target)).begin() as c:
        row=c.exec_driver_sql('SELECT content_fingerprint,enabled FROM documents WHERE id=%s FOR UPDATE',(p['id'],)).mappings().one()
        if not row['enabled'] or row['content_fingerprint']!=p['content_fingerprint']:raise ValueError('asset_parent_changed')
        c.exec_driver_sql('''UPDATE p33_assets SET anchor_json=%s,manual_description=%s,review_status=%s,
            reviewed_at=CASE WHEN %s='approved' THEN CURRENT_TIMESTAMP ELSE reviewed_at END,
            updated_at=CURRENT_TIMESTAMP WHERE id=%s''',
            (next_anchor,next_desc,next_review,next_review,asset_id))
        updated=c.exec_driver_sql('''SELECT a.*,v.original_sha256,v.original_size,
            v.child_document_id,v.manifest_json,v.manifest_sha256,v.index_json,v.status AS parse_status,
            v.parent_fingerprint AS version_parent_fingerprint,v.parent_status_revision,
            v.thumb_path,v.thumb_sha256,v.thumb_mime,v.image_width,v.image_height
            FROM p33_assets a LEFT JOIN p33_asset_versions v ON v.id=a.current_version
            WHERE a.id=%s''',(asset_id,)).mappings().one()
    return dict(updated),changed


def mark_document_media_reviewed(target,document_id,*,expected_parent=None):
    p=parent(target,document_id)
    if expected_parent is not None and expected_parent!=p['content_fingerprint']:raise ValueError('asset_parent_changed')
    with engine_for(str(target)).begin() as c:
        res=c.exec_driver_sql('''UPDATE p33_assets SET review_status='approved',reviewed_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
            WHERE parent_document_id=%s AND asset_role='article_media' AND status!='deleted' AND review_status!='deleted' ''',
            (document_id,))
        return int(res.rowcount or 0)


def soft_delete_media(target,asset_id,*,expected_parent=None,blacklist_duplicate=False,reason='duplicate_junk'):
    asset=get(target,asset_id)
    if not asset or asset.get('asset_role')!='article_media':raise ValueError('asset_not_found')
    p=parent(target,asset['parent_document_id'])
    if expected_parent is not None and expected_parent!=p['content_fingerprint']:raise ValueError('asset_parent_changed')
    original_sha=None
    if asset.get('current_version'):
        with engine_for(str(target)).connect() as c:
            original_sha=c.exec_driver_sql('SELECT original_sha256 FROM p33_asset_versions WHERE id=%s',(asset['current_version'],)).scalar()
    if blacklist_duplicate and original_sha:
        add_blacklist(target,original_sha,reason=reason,original_name=asset.get('original_name'),
                      sample_document_id=asset['parent_document_id'],sample_asset_id=asset_id)
    with engine_for(str(target)).begin() as c:
        disabled=c.exec_driver_sql('''UPDATE documents SET enabled=0 WHERE enabled=1 AND id IN
            (SELECT child_document_id FROM p33_asset_versions WHERE asset_id=%s AND child_document_id IS NOT NULL)''',
            (asset_id,))
        c.exec_driver_sql('''UPDATE p33_assets SET status='deleted',review_status='deleted',
            deleted_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE id=%s''',(asset_id,))
    return {
        'deleted':True,
        'asset_id':asset_id,
        'blacklisted':bool(blacklist_duplicate and original_sha),
        'sha256':original_sha,
        'had_caption':bool((asset.get('manual_description') or '').strip()),
        'had_child_document':bool(disabled.rowcount),
    }


def active_media_captions(target):
    if not available(target):return []
    with engine_for(str(target)).connect() as c:
        rows=c.exec_driver_sql('''SELECT a.id,a.parent_document_id,a.original_name,a.display_order,
            a.anchor_json,a.manual_description,a.current_version,a.status,a.review_status,
            d.title AS parent_title,d.body AS parent_body,d.content_fingerprint AS parent_fingerprint
            FROM p33_assets a JOIN documents d ON d.id=a.parent_document_id
            WHERE a.asset_role='article_media' AND a.status!='deleted' AND a.review_status!='deleted'
              AND COALESCE(TRIM(a.manual_description),'')!='' AND d.enabled=1
              AND d.content_fingerprint=a.parent_fingerprint
            ORDER BY a.parent_document_id,a.display_order,a.id''').mappings().all()
    return [dict(row) for row in rows]


def _media_locator_label(anchor:dict)->str:
    if anchor.get('manual_override') and isinstance(anchor.get('bound_anchors'),list) and anchor['bound_anchors']:
        labels=[]
        for item in anchor['bound_anchors']:
            if not isinstance(item,dict):continue
            p0,p1=item.get('paragraph_start'),item.get('paragraph_end')
            if isinstance(p0,int) and p0>0:
                label=f'第{p0}段' if not isinstance(p1,int) or p1<=p0 else f'第{p0}至第{p1}段'
                if label not in labels:labels.append(label)
        if labels:return f'正文{"、".join(labels)}关联配图'
    prev_p=anchor.get('prev_paragraph_index')
    return f'正文第{prev_p}段关联配图' if prev_p else '正文关联配图'


def related_media_for_source(target,document_id,source):
    if not available(target):return [],0
    try:p=parent(target,document_id)
    except ValueError:return [],0
    rows=list_article_media(target,document_id,include_deleted=False)
    displayable=[
        row for row in rows
        if row.get('current_version') and row.get('thumb_path') and row.get('thumb_sha256')
        and row.get('parent_fingerprint')==p['content_fingerprint']
        and row.get('version_parent_fingerprint')==p['content_fingerprint']
        and row.get('parent_status_revision')==p['status_revision']
    ]
    total=len(displayable)
    if not total:return [],0
    from documents import media_binding
    offsets=(source.get('_candidate_evidence') or {}).get('offsets')
    char_start=offsets[0] if isinstance(offsets,(list,tuple)) and len(offsets)==2 else None
    char_end=offsets[1] if isinstance(offsets,(list,tuple)) and len(offsets)==2 else None
    matched=media_binding.match_media_to_span(
        displayable,p.get('body') or '',char_start=char_start,char_end=char_end,
        locator=source.get('locator') or '',excerpt=source.get('excerpt') or '',
    )
    items=[]
    for row in matched:
        anchor=json.loads(row.get('anchor_json') or '{}')
        items.append({
            'asset_id':row['id'],
            'version_id':row['current_version'],
            'parent_document_id':p['id'],
            'parent_title':p['title'],
            'original_name':row['original_name'],
            'display_order':int(row.get('display_order') or 0),
            'url':f'/api/p33/assets/{row["id"]}/media?version_id={row["current_version"]}',
            'download_url':f'/api/p33/assets/{row["id"]}/original?version_id={row["current_version"]}',
            'detail_url':f'#materials/{p["id"]}?tab=media&asset={row["id"]}',
            'manual_description':(row.get('manual_description') or '').strip(),
            'alt_text':anchor.get('alt_text') or '',
            'locator_label':_media_locator_label(anchor),
            'image_width':row.get('image_width'),
            'image_height':row.get('image_height'),
            'review_status':row.get('review_status'),
        })
    return items,total
