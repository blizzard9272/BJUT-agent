"""Local FAQ drafts and immutable review snapshots; never calls a provider."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import unicodedata
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from faq_evidence import bound_sources, digest, document_versions, evidence, faq_version
from retrieval import IndexUnavailable, source_fingerprint
from file_documents import source_metadata
from pdf_documents import document_pages
from storage import connect
from web_import import ImportProblem, PREVIEW_SECONDS
from web_update import now


class EvidenceInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    document_id: int = Field(gt=0, strict=True)
    excerpt: str = Field(min_length=1, max_length=10000)
    page_number: int | None = Field(default=None, ge=1, le=50, strict=True)
    reviewed_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    status_revision: int = Field(ge=0, strict=True)
    content_revisions: list[int] = Field(min_length=2, max_length=2)


class SaveFAQ(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    expected_version: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    question: str = Field(min_length=1, max_length=1000)
    answer: str = Field(min_length=1, max_length=20000)
    sources: list[EvidenceInput] = Field(min_length=1, max_length=20)


class ReviewFAQ(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: str = Field(pattern=r'^[a-f0-9]{64}$')


def init_faq_schema(db_path):
    from postgres_store import is_postgres, assert_schema
    if is_postgres(db_path):
        assert_schema(db_path)
        return
    with closing(connect(db_path)) as c, c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS faq_versions (
            faq_id INTEGER PRIMARY KEY REFERENCES faqs(id), revision INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS faq_evidence (
            faq_id INTEGER NOT NULL REFERENCES faqs(id), document_id INTEGER NOT NULL REFERENCES documents(id),
            snapshot_json TEXT NOT NULL, PRIMARY KEY(faq_id,document_id));
        CREATE TABLE IF NOT EXISTS faq_save_receipts (
            request_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL, faq_id INTEGER NOT NULL REFERENCES faqs(id), version TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS faq_review_previews (
            preview_id TEXT PRIMARY KEY, faq_id INTEGER NOT NULL REFERENCES faqs(id),
            snapshot_json TEXT NOT NULL, expires_at TEXT NOT NULL, confirmed_version TEXT);
        CREATE TRIGGER IF NOT EXISTS faq_edit_revision AFTER UPDATE ON faqs BEGIN
            INSERT INTO faq_versions(faq_id,revision) VALUES(NEW.id,1)
            ON CONFLICT(faq_id) DO UPDATE SET revision=revision+1;
        END;
        ''')
        for action, alias in [('INSERT', 'NEW'), ('UPDATE', 'NEW'), ('DELETE', 'OLD')]:
            c.execute(f'''CREATE TRIGGER IF NOT EXISTS faq_binding_{action.lower()} AFTER {action} ON faq_sources BEGIN
                INSERT INTO faq_versions(faq_id,revision) VALUES({alias}.faq_id,1)
                ON CONFLICT(faq_id) DO UPDATE SET revision=revision+1;
            END''')


def normalized(question):
    return ' '.join(unicodedata.normalize('NFKC', question).casefold().split())


class FAQService:
    def __init__(self, db_path):
        self.db_path = db_path

    @staticmethod
    def row(c, fid):
        row = c.execute('SELECT * FROM faqs WHERE id=?', (fid,)).fetchone()
        if row is None:
            raise ImportProblem('not_found', '标准问答不存在。', 404)
        return row

    def detail(self, c, row):
        problem = None
        try:
            sources = bound_sources(c, row['id'], self.db_path)
        except (ValueError, IndexUnavailable, TypeError, KeyError):
            problem = '来源已变化、停用或原件失效，请重新选择依据并保存待复核。'
            sources = []
            for binding in c.execute('SELECT * FROM faq_sources WHERE faq_id=? ORDER BY document_id', (row['id'],)):
                d = c.execute('SELECT id,title FROM documents WHERE id=?', (binding['document_id'],)).fetchone()
                sources.append({'document_id': binding['document_id'], 'title': d['title'] if d else '资料缺失',
                                'excerpt': binding['excerpt'], 'invalid': True})
        return dict(row) | {'version': faq_version(c, row), 'sources': sources, 'source_error': problem,
            'available': problem is None and row['review_status'] == 'reviewed' and bool(row['reviewed_at'])}

    def list(self):
        with closing(connect(self.db_path)) as c:
            c.execute('BEGIN')
            return [self.detail(c, r) for r in c.execute('SELECT * FROM faqs ORDER BY id')]

    def get(self, fid):
        with closing(connect(self.db_path)) as c:
            c.execute('BEGIN')
            return self.detail(c, self.row(c, fid))

    def candidate(self, did):
        with closing(connect(self.db_path)) as c:
            c.execute('BEGIN')
            d = c.execute('SELECT * FROM documents WHERE id=?', (did,)).fetchone()
            try:
                if not d or not d['enabled']:
                    raise ValueError('inactive')
                d = dict(d)
                fingerprint = source_fingerprint(d, self.db_path)
                return {k: d[k] for k in ('id','title','body','source_kind','url','file_name')} | source_metadata(d) | {
                    'reviewed_fingerprint': fingerprint, **document_versions(c, did), 'pages': document_pages(d)}
            except (IndexUnavailable, ValueError):
                raise ImportProblem('invalid_source', '资料未启用或原件／正文核验失败，不能选择为依据。', 409) from None

    def validate_inputs(self, c, inputs):
        sources = []
        for item in inputs:
            d = c.execute('SELECT * FROM documents WHERE id=?', (item.document_id,)).fetchone()
            try:
                source = evidence(c, d, item.excerpt, item.page_number, self.db_path)
                if any(source[k] != getattr(item, k) for k in ('reviewed_fingerprint','status_revision','content_revisions')):
                    raise ValueError('版本已变化，请重新读取来源并绑定。')
            except (ValueError, IndexUnavailable) as error:
                raise ImportProblem('invalid_source', str(error), 409) from None
            sources.append(source)
        if len({s['id'] for s in sources}) != len(sources):
            raise ImportProblem('duplicate_source', '同一资料只绑定一次；请在该资料中选择一段连续摘录。', 400)
        return sorted(sources, key=lambda s: s['id'])

    def save(self, fid, request):
        try:
            return self._save(fid, request)
        except sqlite3.Error:
            raise ImportProblem('save_failed', '保存结果暂时无法确认，请重试同份保存或重新读取列表。', 500) from None

    def _save(self, fid, request):
        with closing(connect(self.db_path)) as c, c:
            c.execute('BEGIN IMMEDIATE')
            payload_hash = digest({'id': fid, **request.model_dump()})
            receipt = c.execute('SELECT * FROM faq_save_receipts WHERE request_id=?', (request.request_id,)).fetchone()
            if receipt:
                row = self.row(c, receipt['faq_id'])
                if receipt['payload_hash'] != payload_hash or receipt['version'] != faq_version(c, row):
                    raise ImportProblem('stale_form', '同份保存已处理或记录已变化，请重新读取，不会覆盖新版本。', 409)
                result = self.detail(c, row)
                if result['source_error']:
                    raise ImportProblem('invalid_source', result['source_error'], 409)
                return result
            if fid is None:
                if request.expected_version is not None:
                    raise ImportProblem('stale_form', '新建问答不接受旧记录版本。', 409)
            elif request.expected_version != faq_version(c, self.row(c, fid)):
                raise ImportProblem('stale_form', '标准问答已被修改或来源状态已变化，请重新读取后编辑。', 409)
            if any(normalized(r['question']) == normalized(request.question) and r['id'] != fid
                   for r in c.execute('SELECT id,question FROM faqs')):
                raise ImportProblem('duplicate_question', '该问题已存在，请从列表编辑已有记录。', 409)
            sources = self.validate_inputs(c, request.sources)
            if fid is None:
                fid = c.execute("INSERT INTO faqs(question,answer,review_status) VALUES(?,?,'pending')",
                                (request.question, request.answer)).lastrowid
            else:
                c.execute("UPDATE faqs SET question=?,answer=?,review_status='pending',reviewed_at=NULL WHERE id=?",
                          (request.question, request.answer, fid))
            c.execute('DELETE FROM faq_evidence WHERE faq_id=?', (fid,))
            c.execute('DELETE FROM faq_sources WHERE faq_id=?', (fid,))
            for s in sources:
                c.execute('INSERT INTO faq_sources VALUES(?,?,?,?)', (fid, s['id'], s['reviewed_fingerprint'], s['excerpt']))
                c.execute('INSERT INTO faq_evidence VALUES(?,?,?)', (fid, s['id'], json.dumps(s, ensure_ascii=False)))
            result = self.detail(c, self.row(c, fid))
            c.execute('INSERT INTO faq_save_receipts VALUES(?,?,?,?)', (request.request_id, payload_hash, fid, result['version']))
            return result

    def preview(self, fid, expected_version):
        with closing(connect(self.db_path)) as c, c:
            c.execute('BEGIN IMMEDIATE')
            result = self.detail(c, self.row(c, fid))
            if result['version'] != expected_version or result['review_status'] != 'pending':
                raise ImportProblem('stale_form', '记录已变化或已经复核，请重新读取。', 409)
            if result['source_error']:
                raise ImportProblem('invalid_source', result['source_error'], 409)
            c.execute('DELETE FROM faq_review_previews WHERE confirmed_version IS NULL AND expires_at<=?', (now(),))
            if c.execute('SELECT count(*) FROM faq_review_previews WHERE confirmed_version IS NULL').fetchone()[0] >= 20:
                raise ImportProblem('preview_limit', '待处理复核预览过多，请先取消旧预览。', 429)
            key = uuid4().hex
            expires = (datetime.now(timezone.utc) + timedelta(seconds=PREVIEW_SECONDS)).isoformat()
            c.execute('INSERT INTO faq_review_previews VALUES(?,?,?,?,NULL)', (key, fid, json.dumps(result, ensure_ascii=False), expires))
            return {'preview_id': key, 'expires_at': expires, 'faq': result}

    def confirm(self, key):
        try:
            return self._confirm(key)
        except sqlite3.Error:
            raise ImportProblem('save_failed', '启用结果暂时无法确认，请重试同份复核或重新读取记录；不会重复复核。', 500) from None

    def _confirm(self, key):
        with closing(connect(self.db_path)) as c, c:
            c.execute('BEGIN IMMEDIATE')
            p = c.execute('SELECT * FROM faq_review_previews WHERE preview_id=?', (key,)).fetchone()
            if p is None:
                raise ImportProblem('preview_expired', '复核预览已取消或不存在，请重新核对。', 410)
            result = self.detail(c, self.row(c, p['faq_id']))
            old = json.loads(p['snapshot_json'])
            if result['source_error']:
                raise ImportProblem('invalid_source', result['source_error'], 409)
            if p['confirmed_version']:
                if result['version'] != p['confirmed_version'] or not result['available']:
                    raise ImportProblem('stale_preview', '该复核回执已被后续修改替代，不能重新启用。', 409)
                return result
            if p['expires_at'] <= now():
                raise ImportProblem('preview_expired', '复核预览已过期，请重新核对。', 410)
            if result != old:
                raise ImportProblem('stale_preview', '答案或来源已变化，请重新读取并核对；旧预览不能启用。', 409)
            c.execute("UPDATE faqs SET review_status='reviewed',reviewed_at=? WHERE id=?", (now(), p['faq_id']))
            result = self.detail(c, self.row(c, p['faq_id']))
            c.execute('UPDATE faq_review_previews SET confirmed_version=? WHERE preview_id=?', (result['version'], key))
            return result

    def cancel(self, key):
        with closing(connect(self.db_path)) as c, c:
            c.execute('DELETE FROM faq_review_previews WHERE preview_id=? AND confirmed_version IS NULL', (key,))
        return {'status': 'cancelled'}
