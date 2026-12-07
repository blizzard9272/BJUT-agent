"""Small SQLite store; connections are short-lived and owned by each operation."""

from contextlib import closing
from pathlib import Path
import sqlite3

import tempfile
DEFAULT_DB_PATH = Path(tempfile.gettempdir()) / 'bjut-unconfigured' / 'explicit-target-required.sqlite3'

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('web', 'file')),
    url TEXT,
    file_path TEXT,
    published_at TEXT,
    collected_at TEXT NOT NULL,
    content_fingerprint TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    CHECK ((source_kind = 'web' AND url IS NOT NULL) OR
           (source_kind = 'file' AND file_path IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS documents_web_url
    ON documents(url) WHERE source_kind = 'web';
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    body TEXT NOT NULL,
    locator TEXT,
    page_number INTEGER
);
CREATE TABLE IF NOT EXISTS faqs (
    id INTEGER PRIMARY KEY,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    review_status TEXT NOT NULL DEFAULT 'pending' CHECK (review_status IN ('pending', 'reviewed')),
    reviewed_at TEXT
);
CREATE TABLE IF NOT EXISTS faq_sources (
    faq_id INTEGER NOT NULL REFERENCES faqs(id),
    document_id INTEGER NOT NULL REFERENCES documents(id),
    reviewed_fingerprint TEXT NOT NULL,
    excerpt TEXT NOT NULL,
    PRIMARY KEY (faq_id, document_id)
);
"""


class DocumentConflict(ValueError):
    """A URL already exists with different content or metadata; never overwrite."""


def connect(db_path: Path) -> sqlite3.Connection:
    if db_path == DEFAULT_DB_PATH:
        raise RuntimeError('explicit_database_target_required')
    from security.data_domains import assert_target
    assert_target(db_path)
    from persistence.postgres_store import is_postgres, Connection
    if is_postgres(db_path):
        return Connection(db_path)
    connection = sqlite3.connect(db_path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db(db_path: Path = DEFAULT_DB_PATH) -> None:
    from persistence.postgres_store import is_postgres, assert_schema
    if is_postgres(db_path):
        assert_schema(db_path)
        return
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(db_path)) as connection, connection:
        connection.executescript(SCHEMA)
        connection.execute('BEGIN IMMEDIATE')
        columns = {row['name'] for row in connection.execute('PRAGMA table_info(documents)')}
        for name, kind in [('file_name','TEXT'), ('file_sha256','TEXT'), ('file_size','INTEGER'), ('pages_json','TEXT')]:
            if name not in columns:
                connection.execute(f'ALTER TABLE documents ADD COLUMN {name} {kind}')
        connection.execute('''CREATE TABLE IF NOT EXISTS file_import_receipts (
            preview_id TEXT PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id), result_json TEXT
        )''')


def list_documents(db_path: Path = DEFAULT_DB_PATH) -> list[dict]:
    with closing(connect(db_path)) as connection:
        rows = connection.execute(
            "SELECT id, title, source_kind, url, published_at, collected_at, "
            "content_fingerprint, enabled, file_name, file_size FROM documents ORDER BY id"
        ).fetchall()
    return [dict(row) for row in rows]


def list_document_bodies(db_path: Path = DEFAULT_DB_PATH) -> list[dict]:
    """One local snapshot for pre-send inspection; never an HTTP response."""
    with closing(connect(db_path)) as connection:
        rows = connection.execute('SELECT id,title,body FROM documents ORDER BY id').fetchall()
    return [dict(row) for row in rows]


def list_document_scope(db_path: Path = DEFAULT_DB_PATH) -> list[dict]:
    """Enabled/space columns next to the same local bodies for one scope decision."""
    with closing(connect(db_path)) as connection:
        rows = connection.execute('SELECT * FROM documents ORDER BY id').fetchall()
    return [dict(row) for row in rows]


def get_document(db_path: Path, document_id: int) -> dict | None:
    with closing(connect(db_path)) as connection:
        row = connection.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
    return dict(row) if row is not None else None
