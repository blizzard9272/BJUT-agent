"""Explicit file replacement using immutable bytes, CAS and persistent receipts.

Previews live in SQLite (bounded and expiring); originals are only written during
confirmation. The original import parser/limits and website index recovery are
reused. No filename deduplication or provider requests are added here.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from threading import RLock

from file_documents import read_original, file_fingerprint
from file_import import FileImportService, write_original
from pdf_documents import document_pages
from retrieval import IndexUnavailable
from storage import connect, get_document
from vector_cache import chunk_key
from web_import import ImportProblem, PREVIEW_SECONDS
from web_update import UpdateService, affected_faqs, now


FIELDS = ('title','body','source_kind','url','published_at','file_name','file_path',
          'file_sha256','file_size','pages_json','content_fingerprint')


def snapshot(row):
    return {k:row.get(k) for k in FIELDS}


def visible(row):
    return {k:v for k,v in row.items() if k not in {'file_path','pages_json'}} | {'pages':document_pages(row)}


def init_file_update_schema(db_path):
    from postgres_store import is_postgres, assert_schema
    if is_postgres(db_path):
        assert_schema(db_path)
        return
    with closing(connect(db_path)) as c,c:
        c.execute('''CREATE TABLE IF NOT EXISTS file_update_state (
            document_id INTEGER PRIMARY KEY REFERENCES documents(id),
            updated_at TEXT, revision INTEGER NOT NULL DEFAULT 0)''')
        c.execute('''CREATE TABLE IF NOT EXISTS file_update_previews (
            preview_id TEXT PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
            base_revision INTEGER NOT NULL, before_json TEXT NOT NULL, after_json TEXT NOT NULL,
            raw BLOB, warnings_json TEXT NOT NULL, expires_at TEXT NOT NULL,
            confirmed_at TEXT, confirmed_revision INTEGER, affected_faqs_json TEXT NOT NULL, result_json TEXT)''')


class FileUpdateService(UpdateService):
    preview_table = 'file_update_previews'
    state_table = 'file_update_state'
    init_schema = staticmethod(init_file_update_schema)

    def __init__(self, db_path: Path, *, lock=None, index_builder=None, embedding_builder=None):
        super().__init__(db_path,lock=lock or RLock(),index_builder=index_builder,embedding_builder=embedding_builder)
        self.parser = FileImportService(db_path)

    def document(self, document_id):
        row=get_document(self.db_path,document_id)
        if row is None:raise ImportProblem('not_found','资料不存在。',404)
        if row['source_kind']!='file' or not row['enabled']:
            raise ImportProblem('unsupported_update','仅支持从已启用的文件资料上传新版本。',409,document_id)
        return row

    def preview_data(self, row, faqs=None):
        return {k:row[k] for k in ('preview_id','document_id','expires_at')} | {
            'before':visible(json.loads(row['before_json'])), 'after':visible(json.loads(row['after_json'])),
            'warnings':json.loads(row['warnings_json']), 'affected_faqs':json.loads(row['affected_faqs_json'])}

    def info(self, document_id):
        self.document(document_id);self.init_schema(self.db_path)
        with closing(connect(self.db_path)) as c:
            c.execute('BEGIN')
            state=c.execute('SELECT * FROM file_update_state WHERE document_id=?',(document_id,)).fetchone()
            data=dict(state) if state else {'document_id':document_id,'updated_at':None,'revision':0}
            p=c.execute('''SELECT * FROM file_update_previews WHERE document_id=? AND confirmed_at IS NULL
                AND expires_at>? AND base_revision=? ORDER BY rowid DESC LIMIT 1''',(document_id,now(),data['revision'])).fetchone()
            r=c.execute('''SELECT result_json FROM file_update_previews WHERE document_id=? AND
                confirmed_revision=? ORDER BY rowid DESC LIMIT 1''',(document_id,data['revision'])).fetchone()
            return data | {'pending_preview':self.preview_data(p) if p else None,
                           'last_result':json.loads(r[0]) if r and r[0] else None,
                           'affected_faqs':affected_faqs(c,document_id)}

    def preview(self, document_id, name, raw, title=''):
        with self.lock:
            self.init_schema(self.db_path)
            old=self.document(document_id)
            try:read_original(old,self.db_path)
            except ValueError:
                raise ImportProblem('invalid_source','已有原件或正文无效，未替换；请核对当前资料。',409,document_id) from None
            with closing(connect(self.db_path)) as c:
                state=c.execute('SELECT revision FROM file_update_state WHERE document_id=?',(document_id,)).fetchone()
                revision=state[0] if state else 0
            parsed=self.parser.preview(name,raw,title)
            key=parsed['preview_id']
            candidate=self.parser.previews.pop(key).document
            candidate.setdefault('pages_json',None)
            # Random storage names are not a business change. Existing fingerprint
            # rules stay untouched so historical sources retain their identities.
            unchanged=all(candidate[k]==old.get(k) for k in FIELDS if k not in {'file_path','content_fingerprint'})
            with closing(connect(self.db_path)) as c,c:
                c.execute('BEGIN IMMEDIATE')
                current=c.execute('SELECT * FROM documents WHERE id=?',(document_id,)).fetchone()
                state=c.execute('SELECT revision FROM file_update_state WHERE document_id=?',(document_id,)).fetchone()
                if not current or snapshot(dict(current))!=snapshot(old) or not current['enabled'] or (state[0] if state else 0)!=revision:
                    raise ImportProblem('stale_preview','读取期间资料已变化，请重新选择文件核对。',409,document_id)
                c.execute('DELETE FROM file_update_previews WHERE confirmed_at IS NULL AND expires_at<=?',(now(),))
                if unchanged:
                    # Also supersede earlier pending previews, retaining saved receipts.
                    c.execute('DELETE FROM file_update_previews WHERE document_id=? AND confirmed_at IS NULL',(document_id,))
                else:
                    if c.execute('SELECT count(*) FROM file_update_previews WHERE confirmed_at IS NULL').fetchone()[0]>=20:
                        raise ImportProblem('preview_limit','待处理预览过多，请取消旧预览或十五分钟后重试。',429)
                    c.execute('''INSERT INTO file_update_previews
                        (preview_id,document_id,base_revision,before_json,after_json,raw,warnings_json,expires_at,affected_faqs_json)
                        VALUES(?,?,?,?,?,?,?,?,?)''',(key,document_id,revision,json.dumps(snapshot(old),ensure_ascii=False),
                        json.dumps(candidate,ensure_ascii=False),raw,json.dumps(parsed['warnings'],ensure_ascii=False),
                        (datetime.now(timezone.utc)+timedelta(seconds=PREVIEW_SECONDS)).isoformat(),
                        json.dumps(affected_faqs(c,document_id),ensure_ascii=False)))
                    p=c.execute('SELECT * FROM file_update_previews WHERE preview_id=?',(key,)).fetchone()
                    preview=self.preview_data(p)
            return {'status':'unchanged' if unchanged else 'changed','document_id':document_id,
                    'message':'原件和关键元数据相同，无需替换；成功更新时间保持。' if unchanged else '请核对新版本、格式变化和关联标准问答后确认替换。',
                    'preview':None if unchanged else preview}

    def confirm(self, key):
        with self.lock:
            self.init_schema(self.db_path)
            path=None
            try:
                with closing(connect(self.db_path)) as c,c:
                    c.execute('BEGIN IMMEDIATE')
                    p=c.execute('SELECT * FROM file_update_previews WHERE preview_id=?',(key,)).fetchone()
                    if not p:raise ImportProblem('preview_expired','预览已取消或不存在，请重新选择文件核对。',410)
                    did=p['document_id'];old=json.loads(p['before_json']);new=json.loads(p['after_json'])
                    row=c.execute('SELECT * FROM documents WHERE id=?',(did,)).fetchone()
                    state=c.execute('SELECT revision FROM file_update_state WHERE document_id=?',(did,)).fetchone()
                    revision=state[0] if state else 0
                    current=dict(row) if row else None
                    if p['confirmed_at']:
                        if not current or snapshot(current)!=snapshot(new) or revision!=p['confirmed_revision']:
                            raise ImportProblem('stale_preview','此确认的版本已被后续替换，未再次覆盖资料。',409,did)
                        return json.loads(p['result_json'])
                    if p['expires_at']<=now():raise ImportProblem('preview_expired','预览已过期，请重新选择并核对文件。',410,did)
                    if not current or not current['enabled'] or current['source_kind']!='file' or snapshot(current)!=old or revision!=p['base_revision']:
                        raise ImportProblem('stale_preview','当前资料已变化，此预览不能覆盖新版本，请重新选择文件。',409,did)
                    try:
                        read_original(current,self.db_path)
                        raw=bytes(p['raw'])
                        # Reuse the same bounded parser to verify stored preview bytes.
                        checked=self.parser.preview(new['file_name'],raw,new['title'])
                        parsed=self.parser.previews.pop(checked['preview_id']).document
                        parsed['file_path']=new['file_path'];parsed.setdefault('pages_json',None)
                        parsed['content_fingerprint']=file_fingerprint(parsed)
                        if snapshot(parsed)!=snapshot(new):raise ValueError('preview mismatch')
                    except (ValueError,TypeError):
                        raise ImportProblem('invalid_source','原件或预览校验失败，未替换，请重新核对文件。',409,did) from None
                    faqs=affected_faqs(c,did)
                    if faqs!=json.loads(p['affected_faqs_json']):
                        raise ImportProblem('stale_preview','关联标准问答已变化，请重新预览核对影响。',409,did)
                    ids=[f['id'] for f in faqs]
                    path=write_original(new,raw,self.db_path)
                    c.execute('UPDATE documents SET '+','.join(f'{k}=?' for k in FIELDS)+' WHERE id=?',
                              [new.get(k) for k in FIELDS]+[did])
                    c.execute("UPDATE faqs SET review_status='pending',reviewed_at=NULL WHERE id IN (SELECT faq_id FROM faq_sources WHERE document_id=?)",(did,))
                    tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if 'embedding_cache' in tables:
                        keys=[chunk_key(dict(r)) for r in c.execute('SELECT * FROM chunks WHERE document_id=?',(did,))]
                        c.executemany("DELETE FROM embedding_cache WHERE kind='document' AND cache_key=?",[(k,) for k in keys])
                    if 'embedding_index_state' in tables:
                        c.execute("UPDATE embedding_index_state SET status='stale',error='embedding_source_changed'")
                    c.execute('DELETE FROM chunks WHERE document_id=?',(did,))
                    c.execute("UPDATE retrieval_state SET status='stale',error='source_changed' WHERE id=1")
                    stamp=now()
                    c.execute('''INSERT INTO file_update_state VALUES(?,?,?) ON CONFLICT(document_id)
                        DO UPDATE SET updated_at=excluded.updated_at,revision=excluded.revision''',(did,stamp,revision+1))
                    c.execute('''UPDATE file_update_previews SET confirmed_at=?,confirmed_revision=?,raw=NULL,
                        affected_faqs_json=?,result_json=? WHERE preview_id=?''',
                        (stamp,revision+1,json.dumps(ids),json.dumps(self.result(did,faqs=ids),ensure_ascii=False),key))
            except (OSError,sqlite3.Error):
                # This path is only assigned after our exclusive write succeeded.
                # Never clean existing originals or a filename collision.
                if path is not None:
                    try:path.unlink(missing_ok=True)
                    except OSError:pass
                raise ImportProblem('save_failed','原件或资料保存失败，旧版保持；检查空间和权限后可重试同份确认。',500) from None
            except IndexUnavailable:
                raise ImportProblem('invalid_source','旧资料依据无效，未替换。',409) from None
            return self.reindex(did)

    def cancel(self, key):
        with self.lock:
            self.init_schema(self.db_path)
            with closing(connect(self.db_path)) as c,c:
                c.execute('DELETE FROM file_update_previews WHERE preview_id=? AND confirmed_at IS NULL',(key,))
        return {'status':'cancelled'}
