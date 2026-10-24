"""Reviewed FAQs and conservative source checks; no search or model calls."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from pydantic import BaseModel, ConfigDict, Field

from ingestion import DocumentInput
from storage import DEFAULT_DB_PATH, connect, init_db
from faq_evidence import bound_sources, faq_version
from retrieval import IndexUnavailable


class SourceInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    url: str
    reviewed_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    excerpt: str = Field(min_length=1)


class FAQInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    sources: list[SourceInput] = Field(min_length=1)


class FAQUnavailable(ValueError):
    pass


def valid_source(document: dict, fingerprint: str, excerpt: str) -> bool:
    if document.get('source_kind') != 'web' or not document.get('enabled') or not excerpt.strip():
        return False
    try:
        current = DocumentInput.model_validate({key: document[key] for key in ('title', 'body', 'url', 'published_at')})
        return (current.fingerprint() == document['content_fingerprint'] == fingerprint
                and excerpt in document['body'])
    except (ValueError, KeyError):
        return False


def available_faq(connection: sqlite3.Connection, faq: sqlite3.Row, db_path: Path = DEFAULT_DB_PATH) -> dict | None:
    if faq['review_status'] != 'reviewed' or not faq['reviewed_at'] or not faq['answer'].strip():
        return None
    try:
        if datetime.fromisoformat(faq['reviewed_at']).tzinfo is None:
            return None
    except ValueError:
        return None
    try:
        sources = bound_sources(connection, faq['id'], db_path)
    except (ValueError, IndexUnavailable, KeyError, TypeError):
        return None
    return dict(faq) | {'available': True, 'sources': sources, 'version': faq_version(connection, faq)}


def list_faqs(db_path: Path = DEFAULT_DB_PATH) -> list[dict]:
    with closing(connect(db_path)) as connection:
        connection.execute('BEGIN')  # Question and all source checks share one read snapshot.
        rows = connection.execute('SELECT * FROM faqs ORDER BY id').fetchall()
        return [item for row in rows if (item := available_faq(connection, row, db_path)) is not None]


def get_faq(db_path: Path, faq_id: int) -> dict | None:
    with closing(connect(db_path)) as connection:
        connection.execute('BEGIN')
        row = connection.execute('SELECT * FROM faqs WHERE id=?', (faq_id,)).fetchone()
        if row is None:
            return None
        result = available_faq(connection, row, db_path)
        if result is None:
            raise FAQUnavailable('该标准答案待复核或来源已失效，暂不可用。')
        return result


def prepare_faqs(inputs: list[FAQInput], db_path: Path = DEFAULT_DB_PATH) -> list[dict]:
    init_db(db_path)
    outcomes = []
    with closing(connect(db_path)) as connection, connection:
        connection.execute('BEGIN IMMEDIATE')
        for faq in inputs:
            sources = []
            for source in faq.sources:
                document = connection.execute('SELECT * FROM documents WHERE source_kind=\'web\' AND url=?', (source.url,)).fetchone()
                if document is None or not valid_source(dict(document), source.reviewed_fingerprint, source.excerpt):
                    raise ValueError(f'Source requires review; batch rolled back: {source.url}')
                sources.append({'document_id': document['id'], 'reviewed_fingerprint': source.reviewed_fingerprint, 'excerpt': source.excerpt})
            if len({s['document_id'] for s in sources}) != len(sources):
                raise ValueError('Duplicate source in FAQ')
            existing = connection.execute('SELECT * FROM faqs WHERE question=?', (faq.question,)).fetchall()
            if existing:
                if len(existing) != 1:
                    raise ValueError('Ambiguous existing question; no changes made')
                row = existing[0]
                bindings = [dict(r) for r in connection.execute(
                    'SELECT document_id,reviewed_fingerprint,excerpt FROM faq_sources WHERE faq_id=? ORDER BY document_id', (row['id'],))]
                if row['answer'] != faq.answer or bindings != sorted(sources, key=lambda s: s['document_id']) or available_faq(connection, row, db_path) is None:
                    raise ValueError(f'FAQ changed or requires review; existing data preserved: {faq.question}')
                outcomes.append({'id': row['id'], 'status': 'skipped'})
                continue
            cursor = connection.execute(
                "INSERT INTO faqs (question,answer,review_status,reviewed_at) VALUES (?,?,'reviewed',?)",
                (faq.question, faq.answer, datetime.now(timezone.utc).isoformat()),
            )
            for source in sources:
                connection.execute('INSERT INTO faq_sources (faq_id,document_id,reviewed_fingerprint,excerpt) VALUES (?,?,?,?)',
                                   (cursor.lastrowid, source['document_id'], source['reviewed_fingerprint'], source['excerpt']))
            outcomes.append({'id': cursor.lastrowid, 'status': 'inserted'})
    return outcomes


def main() -> int:
    parser = argparse.ArgumentParser(description='Prepare reviewed FAQs from a pinned, manually checked snapshot; never overwrite/reapprove.')
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('--db', type=Path, default=DEFAULT_DB_PATH)
    args = parser.parse_args()
    try:
        payload = json.loads(args.snapshot.read_text(encoding='utf-8-sig'))
        if not isinstance(payload, list) or not payload:
            raise ValueError('Expected nonempty FAQ JSON array')
        result = prepare_faqs([FAQInput.model_validate(row) for row in payload], args.db.resolve())
    except (ValueError, OSError, sqlite3.Error) as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps({'results': result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
