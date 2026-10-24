"""Checked public HTML -> persisted immutable comparison -> CAS update + FAQ pause.

Network and extraction are exactly the import path. No network runs inside a write
transaction. Receipts commit with content, so an ambiguous response can be retried
without fetching, resaving, reapproving FAQs or re-embedding.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from threading import RLock
from uuid import uuid4

from ingestion import DocumentInput
from retrieval import build_index, prepare_embeddings, load_snapshot, source_fingerprint, IndexUnavailable
from storage import connect, get_document
from vector_cache import chunk_key
from web_import import ArticleFetcher, ImportProblem, PREVIEW_SECONDS, article_url, extract_article


def now():
    return datetime.now(timezone.utc).isoformat()


def init_update_schema(db_path):
    from postgres_store import is_postgres, assert_schema
    if is_postgres(db_path):
        assert_schema(db_path)
        return
    with closing(connect(db_path)) as c, c:
        c.execute('''CREATE TABLE IF NOT EXISTS web_update_state (
            document_id INTEGER PRIMARY KEY REFERENCES documents(id),
            checked_at TEXT, last_check_status TEXT, check_message TEXT,
            updated_at TEXT, revision INTEGER NOT NULL DEFAULT 0)''')
        c.execute('''CREATE TABLE IF NOT EXISTS web_update_previews (
            preview_id TEXT PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
            base_revision INTEGER NOT NULL, before_json TEXT NOT NULL, after_json TEXT NOT NULL,
            warnings_json TEXT NOT NULL, expires_at TEXT NOT NULL,
            confirmed_at TEXT, confirmed_revision INTEGER, affected_faqs_json TEXT, result_json TEXT)''')


def snapshot(row):
    return {k: row[k] for k in ('title', 'body', 'url', 'published_at', 'content_fingerprint')}


def affected_faqs(c, document_id):
    return [dict(r) for r in c.execute('''SELECT f.id,f.question,f.review_status FROM faqs f
        JOIN faq_sources s ON f.id=s.faq_id WHERE s.document_id=? ORDER BY f.id''',(document_id,))]


class UpdateService:
    preview_table = 'web_update_previews'
    state_table = 'web_update_state'
    init_schema = staticmethod(init_update_schema)
    def __init__(self, db_path: Path, *, fetcher=None, lock=None, index_builder=None, embedding_builder=None):
        self.db_path = db_path
        self.fetcher = fetcher or ArticleFetcher()
        self.lock = lock or RLock()
        self.index_builder = index_builder or build_index
        self.embedding_builder = embedding_builder or prepare_embeddings

    def document(self, document_id):
        row = get_document(self.db_path, document_id)
        if row is None:
            raise ImportProblem('not_found', '资料不存在。', 404)
        if row['source_kind'] != 'web' or not row['enabled']:
            raise ImportProblem('unsupported_update', '仅支持已启用的官网网页检查更新。', 409, document_id)
        return row

    def record_check(self, document_id, status, message):
        checked_at = now()
        with closing(connect(self.db_path)) as c, c:
            c.execute('''INSERT INTO web_update_state(document_id,checked_at,last_check_status,check_message)
                VALUES(?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET
                checked_at=excluded.checked_at,last_check_status=excluded.last_check_status,check_message=excluded.check_message''',
                (document_id, checked_at, status, message))
        return checked_at

    def preview_data(self, row, faqs):
        return {k: row[k] for k in ('preview_id', 'document_id', 'expires_at')} | {
            'before': json.loads(row['before_json']), 'after': json.loads(row['after_json']),
            'warnings': json.loads(row['warnings_json']),
            'affected_faqs': json.loads(row['affected_faqs_json']) if row['affected_faqs_json'] else faqs}

    def info(self, document_id):
        self.document(document_id)
        init_update_schema(self.db_path)
        with closing(connect(self.db_path)) as c:
            c.execute('BEGIN')
            state = c.execute('SELECT * FROM web_update_state WHERE document_id=?',(document_id,)).fetchone()
            result = dict(state) if state else {'document_id': document_id, 'checked_at': None,
                'last_check_status': None, 'check_message': None, 'updated_at': None, 'revision': 0}
            faqs = affected_faqs(c, document_id)
            preview = c.execute('''SELECT * FROM web_update_previews WHERE document_id=? AND
                confirmed_at IS NULL AND expires_at>? AND base_revision=? ORDER BY rowid DESC LIMIT 1''',
                (document_id, now(), result['revision'])).fetchone()
            result['pending_preview'] = self.preview_data(preview, faqs) if preview else None
            receipt = c.execute('''SELECT result_json FROM web_update_previews WHERE document_id=?
                AND confirmed_revision=? ORDER BY rowid DESC LIMIT 1''',(document_id,result['revision'])).fetchone()
            result['last_result'] = json.loads(receipt[0]) if receipt and receipt[0] else None
            result['affected_faqs'] = faqs
        return result

    def check(self, document_id):
        from data_domains import require_egress
        require_egress('web_http',self.db_path)
        # The import and update services share this lock AND the rate-limited fetcher.
        if not self.lock.acquire(blocking=False):
            raise ImportProblem('busy', '正在读取或保存另一篇官网资料，请稍后再试。', 429)
        try:
            init_update_schema(self.db_path)
            old = self.document(document_id)
            with closing(connect(self.db_path)) as c:
                state = c.execute('SELECT revision FROM web_update_state WHERE document_id=?',(document_id,)).fetchone()
                revision = state[0] if state else 0
            try:
                source_fingerprint(old, self.db_path)
                url = article_url(old['url'])
                final_url, raw = self.fetcher.read(url)
                if article_url(final_url) != url:
                    raise ImportProblem('url_changed', '官网跳转后的链接与已收录链接不同，未合并或更新；请人工核对来源位置。', 409, document_id)
                document, warnings = extract_article(raw, final_url)
            except RecursionError:
                error = ImportProblem('unreliable_extraction', '网页结构过于复杂，保留当前资料；请查看官网原文。')
                self.record_check(document_id, 'failed', str(error))
                raise error from None
            except (ImportProblem, IndexUnavailable) as error:
                self.record_check(document_id, 'failed', str(error))
                if isinstance(error, ImportProblem): raise
                raise ImportProblem('invalid_source', '已有正文或指纹异常，未继续更新；请核对当前资料。', 409, document_id) from None
            except (ValueError, OSError):
                message = '本次读取或正文校验未通过，已保留当前资料；请查看官网原文后重试。'
                self.record_check(document_id, 'failed', message)
                raise ImportProblem('unreliable_extraction', message, 400, document_id) from None
            after = document.model_dump(mode='json') | {'content_fingerprint': document.fingerprint()}
            unchanged = after == snapshot(old)
            message = '检查完成，原文没有变化；最近成功收录时间保持。' if unchanged else '检测到变化，请核对前后内容；确认前保留当前版本。'
            checked_at = now()
            key = uuid4().hex
            with closing(connect(self.db_path)) as c, c:
                c.execute('BEGIN IMMEDIATE')
                current = c.execute('SELECT * FROM documents WHERE id=?',(document_id,)).fetchone()
                state = c.execute('SELECT revision FROM web_update_state WHERE document_id=?',(document_id,)).fetchone()
                if not current or snapshot(current) != snapshot(old) or not current['enabled'] or (state[0] if state else 0) != revision:
                    raise ImportProblem('stale_preview', '读取期间资料已变化，请重新检查，未覆盖任何正文。', 409, document_id)
                # A fresh check supersedes earlier unconfirmed snapshots. Confirmed receipts remain.
                if unchanged:
                    c.execute('DELETE FROM web_update_previews WHERE document_id=? AND confirmed_at IS NULL',(document_id,))
                c.execute('DELETE FROM web_update_previews WHERE confirmed_at IS NULL AND expires_at<=?',(checked_at,))
                c.execute('''INSERT INTO web_update_state(document_id,checked_at,last_check_status,check_message)
                    VALUES(?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET checked_at=excluded.checked_at,
                    last_check_status=excluded.last_check_status,check_message=excluded.check_message''',
                    (document_id, checked_at, 'unchanged' if unchanged else 'changed', message))
                if not unchanged:
                    count = c.execute('SELECT count(*) FROM web_update_previews WHERE confirmed_at IS NULL').fetchone()[0]
                    if count >= 20:
                        raise ImportProblem('preview_limit', '待处理预览过多，请取消旧预览或十五分钟后再试。', 429)
                    c.execute('''INSERT INTO web_update_previews
                        (preview_id,document_id,base_revision,before_json,after_json,warnings_json,expires_at,affected_faqs_json)
                        VALUES(?,?,?,?,?,?,?,?)''',(key,document_id,revision,json.dumps(snapshot(old),ensure_ascii=False),
                        json.dumps(after,ensure_ascii=False),json.dumps(warnings,ensure_ascii=False),
                        (datetime.now(timezone.utc)+timedelta(seconds=PREVIEW_SECONDS)).isoformat(),
                        json.dumps(affected_faqs(c,document_id),ensure_ascii=False)))
                    row = c.execute('SELECT * FROM web_update_previews WHERE preview_id=?',(key,)).fetchone()
                    preview = self.preview_data(row, affected_faqs(c,document_id))
            return {'status': 'unchanged' if unchanged else 'changed', 'document_id': document_id,
                    'checked_at': checked_at, 'message': message, 'preview': None if unchanged else preview}
        finally:
            self.lock.release()

    @staticmethod
    def result(document_id, bm25='pending', semantic='pending', faqs=None):
        status = 'updated' if bm25 == 'ready' and semantic in {'ready','disabled'} else (
            'updated_semantic_degraded' if bm25 == 'ready' else 'updated_index_failed' if bm25 == 'failed' else 'updated_index_pending')
        message = {'updated': '资料已更新，关键词索引已就绪。' + ('语义索引已就绪。' if semantic == 'ready' else '语义检索未启用。'),
            'updated_semantic_degraded': '资料已更新，关键词索引有效；语义索引暂不可用，已降级为关键词检索，可重试语义索引。',
            'updated_index_failed': '资料已保存，关键词索引建立失败，检索已暂停；请重试建立索引，无需重复更新。',
            'updated_index_pending': '资料已保存，索引尚未完成，检索已暂停；请重试建立索引，无需重复更新。'}[status]
        return {'status':status,'document_id':document_id,'bm25_status':bm25,'semantic_status':semantic,
                'affected_faq_ids':faqs or [],'message':message+' 关联标准问答保持待复核，未自动批准。'}

    def confirm(self, key):
        with self.lock:
            init_update_schema(self.db_path)
            with closing(connect(self.db_path)) as c, c:
                c.execute('BEGIN IMMEDIATE')
                row = c.execute('SELECT * FROM web_update_previews WHERE preview_id=?',(key,)).fetchone()
                if row is None:
                    raise ImportProblem('preview_expired', '预览已取消或不存在，请重新检查。', 410)
                did = row['document_id']
                old, new = json.loads(row['before_json']), json.loads(row['after_json'])
                current = c.execute('SELECT * FROM documents WHERE id=?',(did,)).fetchone()
                state = c.execute('SELECT * FROM web_update_state WHERE document_id=?',(did,)).fetchone()
                revision = state['revision'] if state else 0
                if row['confirmed_at']:
                    if not current or snapshot(current) != new or revision != row['confirmed_revision']:
                        raise ImportProblem('stale_preview', '此确认对应的版本已被后续更新替代，未再次覆盖资料。', 409, did)
                    return json.loads(row['result_json'])
                if row['expires_at'] <= now():
                    raise ImportProblem('preview_expired', '预览已过期，请重新检查并核对后确认。', 410, did)
                if not current or not current['enabled'] or current['source_kind'] != 'web' or snapshot(current) != old or revision != row['base_revision']:
                    raise ImportProblem('stale_preview', '当前资料已变化，此预览不能覆盖新版本，请重新检查。', 409, did)
                # Verify actual content too, never trust just a stored digest.
                source_fingerprint(dict(current), self.db_path)
                if new['url'] != old['url'] or c.execute("SELECT id FROM documents WHERE source_kind='web' AND url=? AND id<>?",(new['url'],did)).fetchone():
                    raise ImportProblem('url_changed', '来源链接已变化或与其他资料冲突，未合并资料。', 409, did)
                candidate = DocumentInput.model_validate({k:new[k] for k in ('title','body','url','published_at')})
                if candidate.fingerprint() != new['content_fingerprint']:
                    raise ImportProblem('invalid_preview', '预览校验失败，请重新检查官网。', 409, did)
                faqs = affected_faqs(c,did)
                if faqs != json.loads(row['affected_faqs_json']):
                    raise ImportProblem('stale_preview', '关联标准问答已变化，请重新检查并核对影响后确认。', 409, did)
                ids = [f['id'] for f in faqs]
                updated_at = now()
                c.execute('''UPDATE documents SET title=?,body=?,published_at=?,content_fingerprint=? WHERE id=?''',
                          (new['title'],new['body'],new['published_at'],new['content_fingerprint'],did))
                c.execute('''UPDATE faqs SET review_status='pending',reviewed_at=NULL WHERE id IN
                    (SELECT faq_id FROM faq_sources WHERE document_id=?)''',(did,))
                # Invalidate before any rebuild/network wait. A crash cannot expose old evidence.
                tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if 'embedding_cache' in tables:
                    keys = [chunk_key(dict(r)) for r in c.execute('SELECT * FROM chunks WHERE document_id=?',(did,))]
                    c.executemany("DELETE FROM embedding_cache WHERE kind='document' AND cache_key=?",[(k,) for k in keys])
                if 'embedding_index_state' in tables:
                    c.execute("UPDATE embedding_index_state SET status='stale',error='embedding_source_changed'")
                c.execute('DELETE FROM chunks WHERE document_id=?',(did,))
                c.execute("UPDATE retrieval_state SET status='stale',error='source_changed' WHERE id=1")
                c.execute('UPDATE web_update_state SET updated_at=?,revision=? WHERE document_id=?',(updated_at,revision+1,did))
                initial = self.result(did,faqs=ids)
                c.execute('''UPDATE web_update_previews SET confirmed_at=?,confirmed_revision=?,
                    affected_faqs_json=?,result_json=? WHERE preview_id=?''',
                    (updated_at,revision+1,json.dumps(ids),json.dumps(initial,ensure_ascii=False),key))
            return self.reindex(did)

    def cancel(self, key):
        with self.lock:
            init_update_schema(self.db_path)
            with closing(connect(self.db_path)) as c, c:
                c.execute('DELETE FROM web_update_previews WHERE preview_id=? AND confirmed_at IS NULL',(key,))
        return {'status':'cancelled'}

    def reindex(self, document_id):
        with self.lock:
            self.document(document_id)
            self.init_schema(self.db_path)
            with closing(connect(self.db_path)) as c:
                receipt = c.execute(f'''SELECT p.* FROM {self.preview_table} p JOIN {self.state_table} s ON
                    p.document_id=s.document_id AND p.confirmed_revision=s.revision
                    WHERE p.document_id=? AND p.confirmed_at IS NOT NULL ORDER BY p.rowid DESC LIMIT 1''',(document_id,)).fetchone()
            if not receipt:
                raise ImportProblem('no_update', '当前资料没有待恢复的更新，不需要重建索引。', 409, document_id)
            ids = json.loads(receipt['affected_faqs_json'])
            try:
                try:
                    load_snapshot(self.db_path)
                except IndexUnavailable:
                    built = self.index_builder(self.db_path)
                    load_snapshot(self.db_path)  # A builder's return value alone is not readiness proof.
                    embedding = built.get('embedding',{})
                else:
                    # Retrying semantic failure must not rebuild valid BM25 or resave the document.
                    embedding = self.embedding_builder(self.db_path)
                semantic = 'ready' if embedding.get('status') == 'ready' else ('disabled' if embedding.get('reason') == 'embedding_disabled' else 'degraded')
                result = self.result(document_id,'ready',semantic,ids)
            except Exception:
                try:
                    load_snapshot(self.db_path)
                except IndexUnavailable:
                    with closing(connect(self.db_path)) as c, c:
                        c.execute("UPDATE retrieval_state SET status='failed',error='update_index_failed' WHERE id=1")
                    result = self.result(document_id,'failed','pending',ids)
                else:
                    result = self.result(document_id,'ready','degraded',ids)
            with closing(connect(self.db_path)) as c, c:
                # Do not attach a late completion to a newer content revision.
                c.execute(f'UPDATE {self.preview_table} SET result_json=? WHERE preview_id=?',
                          (json.dumps(result,ensure_ascii=False),receipt['preview_id']))
            return result
