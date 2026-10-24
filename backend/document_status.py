"""Previewed, reversible status changes. Content and originals are never rewritten."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from uuid import uuid4

from storage import connect, get_document
from retrieval import source_fingerprint, IndexUnavailable, load_snapshot
from vector_cache import chunk_key
from web_import import ImportProblem, PREVIEW_SECONDS
from web_update import UpdateService, affected_faqs, init_update_schema, now
from file_update import init_file_update_schema, snapshot
from faq_evidence import faq_version
from faqs import available_faq


def init_status_schema(db_path):
    from postgres_store import is_postgres, assert_schema
    if is_postgres(db_path):
        assert_schema(db_path)
        return
    init_update_schema(db_path)
    init_file_update_schema(db_path)
    with closing(connect(db_path)) as c, c:
        c.execute('''CREATE TABLE IF NOT EXISTS document_status_state (
            document_id INTEGER PRIMARY KEY REFERENCES documents(id),
            changed_at TEXT, revision INTEGER NOT NULL DEFAULT 0)''')
        c.execute('''CREATE TABLE IF NOT EXISTS document_status_previews (
            preview_id TEXT PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
            base_revision INTEGER NOT NULL, before_json TEXT NOT NULL,
            target_enabled INTEGER NOT NULL CHECK(target_enabled IN (0,1)),
            expires_at TEXT NOT NULL, confirmed_at TEXT, confirmed_revision INTEGER,
            affected_faqs_json TEXT NOT NULL, result_json TEXT)''')


def revision(c, document_id):
    row = c.execute('SELECT revision FROM document_status_state WHERE document_id=?', (document_id,)).fetchone()
    return row[0] if row else 0


def current_snapshot(c, row):
    versions = []
    for table in ('web_update_state', 'file_update_state'):
        value = c.execute(f'SELECT revision FROM {table} WHERE document_id=?', (row['id'],)).fetchone()
        versions.append(value[0] if value else 0)
    return snapshot(dict(row)) | {'enabled': bool(row['enabled']), 'content_revisions': versions}


def status_catalog(db_path):
    with closing(connect(db_path)) as c:
        c.execute('BEGIN')
        documents = [dict(r) for r in c.execute('''SELECT d.id,d.enabled,d.content_fingerprint,
            COALESCE(s.revision,0) AS status_revision FROM documents d
            LEFT JOIN document_status_state s ON s.document_id=d.id ORDER BY d.id''')]
        faqs = [{'id': r['id'], 'review_status': r['review_status'], 'version': faq_version(c,r),
                 'available': available_faq(c,r,db_path) is not None} for r in c.execute('SELECT * FROM faqs ORDER BY id')]
    return {'documents': documents, 'faqs': faqs}


class DocumentStatusService(UpdateService):
    preview_table = 'document_status_previews'
    state_table = 'document_status_state'
    init_schema = staticmethod(init_status_schema)

    def document(self, document_id):
        row = get_document(self.db_path, document_id)
        if row is None:
            raise ImportProblem('not_found', '资料不存在。', 404)
        return row

    @staticmethod
    def preview_data(row):
        before = json.loads(row['before_json'])
        return {k: row[k] for k in ('preview_id', 'document_id', 'expires_at')} | {
            'target_enabled': bool(row['target_enabled']),
            'document': {k: before[k] for k in ('title','source_kind','file_name','url','content_fingerprint','enabled')},
            'affected_faqs': json.loads(row['affected_faqs_json'])}

    def info(self, document_id):
        self.init_schema(self.db_path)
        with closing(connect(self.db_path)) as c:
            c.execute('BEGIN')
            row = c.execute('SELECT * FROM documents WHERE id=?', (document_id,)).fetchone()
            if row is None:
                raise ImportProblem('not_found', '资料不存在。', 404)
            rev = revision(c, document_id)
            p = c.execute('''SELECT * FROM document_status_previews WHERE document_id=?
                AND base_revision=? AND confirmed_at IS NULL AND expires_at>? ORDER BY rowid DESC LIMIT 1''',
                (document_id, rev, now())).fetchone()
            receipt = c.execute('''SELECT * FROM document_status_previews WHERE document_id=?
                AND confirmed_revision=? AND confirmed_at IS NOT NULL ORDER BY rowid DESC LIMIT 1''', (document_id,rev)).fetchone()
            # A later content update supersedes this status receipt's index result.
            last = json.loads(receipt['result_json']) if receipt and self.matches(c, receipt, row, confirmed=True) else None
            return {'document_id': document_id, 'enabled': bool(row['enabled']), 'revision': rev,
                'pending_preview': self.preview_data(p) if p and self.matches(c,p,row) else None,
                'last_result': last, 'affected_faqs': affected_faqs(c, document_id)}

    @staticmethod
    def matches(c, preview, row, *, confirmed=False):
        old = json.loads(preview['before_json'])
        current = current_snapshot(c, row)
        if confirmed:
            old['enabled'] = bool(preview['target_enabled'])
            old['content_revisions'] = [v+1 for v in old['content_revisions']]
        return current == old

    def preview(self, document_id, target_enabled):
        with self.lock:
            self.init_schema(self.db_path)
            with closing(connect(self.db_path)) as c, c:
                c.execute('BEGIN IMMEDIATE')
                row = c.execute('SELECT * FROM documents WHERE id=?', (document_id,)).fetchone()
                if row is None:
                    raise ImportProblem('not_found', '资料不存在。', 404)
                if bool(row['enabled']) == target_enabled:
                    raise ImportProblem('state_unchanged', '资料已处于该状态，请重新读取详情。', 409, document_id)
                if target_enabled:
                    self.verify(dict(row))
                c.execute('DELETE FROM document_status_previews WHERE confirmed_at IS NULL AND expires_at<=?', (now(),))
                if c.execute('SELECT count(*) FROM document_status_previews WHERE confirmed_at IS NULL').fetchone()[0] >= 20:
                    raise ImportProblem('preview_limit', '待处理预览过多，请先取消旧预览或稍后再试。', 429)
                key = uuid4().hex
                c.execute('''INSERT INTO document_status_previews
                    (preview_id,document_id,base_revision,before_json,target_enabled,expires_at,affected_faqs_json)
                    VALUES(?,?,?,?,?,?,?)''', (key, document_id, revision(c, document_id),
                    json.dumps(current_snapshot(c,row),ensure_ascii=False), int(target_enabled),
                    (datetime.now(timezone.utc)+timedelta(seconds=PREVIEW_SECONDS)).isoformat(),
                    json.dumps(affected_faqs(c,document_id),ensure_ascii=False)))
                return self.preview_data(c.execute('SELECT * FROM document_status_previews WHERE preview_id=?',(key,)).fetchone())

    def verify(self, row):
        try:
            source_fingerprint(row, self.db_path)
        except IndexUnavailable:
            raise ImportProblem('invalid_source', '正文、内容指纹或文件原件核验失败，未恢复；请核对资料。', 409, row['id']) from None

    def confirm(self, key):
        try:
            return self._confirm(key)
        except sqlite3.Error:
            raise ImportProblem('save_failed', '状态保存暂时无法确认，请重新读取记录或重试同一确认；不会重复切换状态。', 500) from None

    def _confirm(self, key):
        with self.lock:
            self.init_schema(self.db_path)
            with closing(connect(self.db_path)) as c, c:
                c.execute('BEGIN IMMEDIATE')
                p = c.execute('SELECT * FROM document_status_previews WHERE preview_id=?',(key,)).fetchone()
                if not p:
                    raise ImportProblem('preview_expired', '预览已取消或不存在，请重新查看影响。', 410)
                did = p['document_id']
                row = c.execute('SELECT * FROM documents WHERE id=?',(did,)).fetchone()
                rev = revision(c,did)
                if p['confirmed_at']:
                    if not row or rev != p['confirmed_revision'] or not self.matches(c,p,row,confirmed=True):
                        raise ImportProblem('stale_preview', '此确认已被后续操作替代，未重新切换状态。', 409, did)
                    return json.loads(p['result_json'])
                if p['expires_at'] <= now():
                    raise ImportProblem('preview_expired', '预览已过期，请重新核对影响。', 410, did)
                if not row or rev != p['base_revision'] or not self.matches(c,p,row):
                    raise ImportProblem('stale_preview', '资料或状态已变化，请重新查看影响后确认。', 409, did)
                faqs = affected_faqs(c,did)
                if faqs != json.loads(p['affected_faqs_json']):
                    raise ImportProblem('stale_preview', '关联标准问答已变化，请重新核对影响。', 409, did)
                if p['target_enabled']:
                    self.verify(dict(row))  # Repeat after preview, immediately before the write.
                c.execute('UPDATE documents SET enabled=? WHERE id=?',(p['target_enabled'],did))
                c.execute("UPDATE faqs SET review_status='pending',reviewed_at=NULL WHERE id IN (SELECT faq_id FROM faq_sources WHERE document_id=?)",(did,))
                tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if 'embedding_cache' in tables:
                    keys = [chunk_key(dict(r)) for r in c.execute('SELECT * FROM chunks WHERE document_id=?',(did,))]
                    c.executemany("DELETE FROM embedding_cache WHERE kind='document' AND cache_key=?",[(k,) for k in keys])
                if 'embedding_index_state' in tables:
                    c.execute("UPDATE embedding_index_state SET status='stale',error='embedding_source_changed'")
                c.execute('DELETE FROM chunks WHERE document_id=?',(did,))
                c.execute("UPDATE retrieval_state SET status='stale',error='source_status_changed' WHERE id=1")
                stamp = now()
                c.execute('''INSERT INTO document_status_state VALUES(?,?,?) ON CONFLICT(document_id)
                    DO UPDATE SET changed_at=excluded.changed_at,revision=excluded.revision''',(did,stamp,rev+1))
                # Both monotonic counters move on every toggle, even when the content returns unchanged.
                # Do not touch checked_at / updated_at: a state change is not a content update.
                for table in ('web_update_state','file_update_state'):
                    c.execute(f'''INSERT INTO {table}(document_id,revision) VALUES(?,1)
                        ON CONFLICT(document_id) DO UPDATE SET revision={table}.revision+1''',(did,))
                ids = [f['id'] for f in faqs]
                initial = self.result(did, faqs=ids, enabled=bool(p['target_enabled']))
                c.execute('''UPDATE document_status_previews SET confirmed_at=?,confirmed_revision=?,
                    affected_faqs_json=?,result_json=? WHERE preview_id=?''',
                    (stamp,rev+1,json.dumps(ids),json.dumps(initial,ensure_ascii=False),key))
            return self.reindex(did, expected_revision=rev+1)

    def result(self, document_id, bm25='pending', semantic='pending', faqs=None, *, enabled=None):
        if enabled is None:
            enabled = bool(self.document(document_id)['enabled'])
        action = '恢复' if enabled else '停用'
        message = f'资料已{action}，ID、正文、首次收录时间和原件保持。'
        if bm25 != 'ready':
            message += '关键词索引未就绪，检索已暂停；可重试建立索引，无需重复切换状态。'
        elif semantic == 'degraded':
            message += '关键词索引已就绪；语义索引暂不可用，已降级，可重试语义索引。'
        else:
            message += '关键词索引已就绪。' + ('语义索引已就绪。' if semantic == 'ready' else '语义检索未启用。')
        if not enabled:
            message += '本篇已退出问答检索与来源。'
        return {'status':'restored' if enabled else 'disabled', 'document_id':document_id, 'enabled':enabled,
            'bm25_status':bm25,'semantic_status':semantic,'affected_faq_ids':faqs or [],
            'message':message+' 关联标准问答保持待复核，未自动批准。'}

    def reindex(self, document_id, *, expected_revision=None):
        with self.lock:
            self.init_schema(self.db_path)
            info = self.info(document_id)
            if not info['last_result']:
                raise ImportProblem('no_update', '当前状态记录已被后续操作替代，请重新读取详情。', 409, document_id)
            if expected_revision is not None and info['revision'] != expected_revision:
                raise ImportProblem('stale_preview', '状态已被后续操作替代，未覆盖新状态，请重新读取详情。', 409, document_id)
            result = super().reindex(document_id)
            current = self.info(document_id)
            if current['revision'] != info['revision'] or not current['last_result']:
                raise ImportProblem('stale_preview', '索引处理期间资料或状态已变化，未覆盖新状态，请重新读取详情。', 409, document_id)
            return result

    def cancel(self, key):
        with self.lock:
            self.init_schema(self.db_path)
            with closing(connect(self.db_path)) as c, c:
                c.execute('DELETE FROM document_status_previews WHERE preview_id=? AND confirmed_at IS NULL',(key,))
        return {'status':'cancelled'}
