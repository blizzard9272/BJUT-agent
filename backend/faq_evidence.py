"""Canonical FAQ evidence, shared by maintenance and the no-model read path."""
from hashlib import sha256
import json
import re

from file_documents import source_metadata
from pdf_documents import document_pages
from retrieval import source_fingerprint, IndexUnavailable


def exists(c, table):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def document_versions(c, did):
    values = []
    for table in ('document_status_state', 'web_update_state', 'file_update_state'):
        row = c.execute(f'SELECT revision FROM {table} WHERE document_id=?', (did,)).fetchone() if exists(c, table) else None
        values.append(row[0] if row else 0)
    return {'status_revision': values[0], 'content_revisions': values[1:]}


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def faq_version(c, faq):
    row = c.execute('SELECT revision FROM faq_versions WHERE faq_id=?', (faq['id'],)).fetchone() if exists(c, 'faq_versions') else None
    bindings = [dict(r) for r in c.execute('SELECT * FROM faq_sources WHERE faq_id=? ORDER BY document_id', (faq['id'],))]
    details = [dict(r) for r in c.execute('SELECT * FROM faq_evidence WHERE faq_id=? ORDER BY document_id', (faq['id'],))] if exists(c, 'faq_evidence') else []
    return digest({'faq': dict(faq), 'revision': row[0] if row else 0, 'bindings': bindings, 'details': details})


def evidence(c, document, excerpt, page_number, db_path):
    if not document or not document['enabled'] or not excerpt.strip():
        raise ValueError('来源未启用、缺失或摘录为空。')
    document = dict(document)
    fingerprint = source_fingerprint(document, db_path)
    pages = document_pages(document)
    if pages is not None:
        page = next((p for p in pages if p['page_number'] == page_number), None)
        if not page or excerpt not in page['body']:
            raise ValueError('摘录不属于所选PDF物理页。')
        body = page['body']
        prefix = f'第{page_number}页；'
    else:
        if page_number is not None:
            raise ValueError('非PDF资料不能绑定页码。')
        body, prefix = document['body'], ''
        if excerpt not in body:
            raise ValueError('摘录不属于当前收录原文。')
    offset = body.index(excerpt)
    paragraph = len(re.split(r'\n\s*\n', body[:offset]))
    return {k: document[k] for k in ('id', 'title', 'url', 'published_at', 'collected_at')} | source_metadata(document) | {
        'document_id': document['id'], 'excerpt': excerpt, 'reviewed_fingerprint': fingerprint,
        **document_versions(c, document['id']), 'page_number': page_number,
        'locator': f'{prefix}第{paragraph}段；字符{offset + 1}—{offset + len(excerpt)}',
        'view_url': f'/api/documents/{document["id"]}/pages/{page_number}' if pages is not None else None}


def bound_sources(c, faq_id, db_path):
    bindings = c.execute('SELECT * FROM faq_sources WHERE faq_id=? ORDER BY document_id', (faq_id,)).fetchall()
    if not bindings:
        raise ValueError('至少需要一条真实来源。')
    sources = []
    for binding in bindings:
        document = c.execute('SELECT * FROM documents WHERE id=?', (binding['document_id'],)).fetchone()
        detail = c.execute('SELECT snapshot_json FROM faq_evidence WHERE faq_id=? AND document_id=?',
                           (faq_id, binding['document_id'])).fetchone() if exists(c, 'faq_evidence') else None
        pinned = json.loads(detail[0]) if detail else None
        # Historical web FAQs have no extra binding; file FAQs must be explicitly reviewed here.
        if not pinned and (not document or document['source_kind'] != 'web'):
            raise ValueError('文件来源尚未核对定位，请编辑并保存。')
        source = evidence(c, document, binding['excerpt'], pinned.get('page_number') if pinned else None, db_path)
        if source['reviewed_fingerprint'] != binding['reviewed_fingerprint'] or (pinned and pinned != source):
            raise ValueError('来源内容、定位或版本已变化，请重新绑定并复核。')
        sources.append(source)
    return sources
