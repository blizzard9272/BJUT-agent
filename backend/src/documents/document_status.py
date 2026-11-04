"""Read-only historical availability/revision compatibility; no status mutation API."""
from contextlib import closing
from persistence.storage import connect

def init_status_schema(db_path):
    from persistence.postgres_store import is_postgres, assert_schema
    if is_postgres(db_path):
        assert_schema(db_path)
        return
    with closing(connect(db_path)) as c, c:
        c.execute("""CREATE TABLE IF NOT EXISTS document_status_state (
            document_id INTEGER PRIMARY KEY REFERENCES documents(id),
            changed_at TEXT, revision INTEGER NOT NULL DEFAULT 0)""")

def status_catalog(db_path):
    with closing(connect(db_path)) as c:
        documents=[dict(r) for r in c.execute("""SELECT d.id,d.enabled,d.content_fingerprint,
            COALESCE(s.revision,0) AS status_revision FROM documents d
            LEFT JOIN document_status_state s ON s.document_id=d.id ORDER BY d.id""")]
    # Empty historical response field; never read FAQ records/implementation.
    return {'documents':documents,'faqs':[]}
