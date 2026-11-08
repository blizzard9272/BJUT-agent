"""Per-file consent for sending uploaded text to the external model and embedding provider."""
from contextlib import closing
import re
from urllib.parse import urlsplit
from persistence.storage import connect, get_document
from documents.file_documents import read_original
from retrieval.search import load_snapshot

def is_public_school_source(document):
 from security.data_domains import public_url
 if not public_url(document.get('url')): return False
 try:
  p=urlsplit(document.get('url') or ''); host=(p.hostname or '').lower().rstrip('.')
  return document.get('source_kind')=='web' and p.scheme=='https' and (host=='bjut.edu.cn' or host.endswith('.bjut.edu.cn')) and p.username is None and p.password is None
 except (ValueError,TypeError): return False

def init_schema(db_path):
 from persistence.postgres_store import is_postgres, assert_schema
 if is_postgres(db_path):
  assert_schema(db_path)
  return
 with closing(connect(db_path)) as c,c:
  c.execute('''CREATE TABLE IF NOT EXISTS rag_external_approvals(
   document_id INTEGER PRIMARY KEY, content_fingerprint TEXT NOT NULL,
   status_revision INTEGER NOT NULL, allowed INTEGER NOT NULL CHECK(allowed IN (0,1)),
   updated_at TEXT NOT NULL)''')

def document_allowed(db_path, document):
 from security.cloud_scope import configuration, document_allowed as cloud_allowed
 cloud=configuration(db_path)
 if cloud and cloud.get('embedding'):return cloud_allowed(db_path,document)
 from security.data_domains import policy
 value=policy(db_path)
 if value and (value['data_domain']=='internal_simulated' or not value['external_allowed']): return False
 import os
 if not os.environ.get('BJUT_RAG_BUDGET_DB'):
  return True
 if is_public_school_source(document): return True
 if document.get('source_kind')!='file': return False
 init_schema(db_path)
 with closing(connect(db_path)) as c:
  row=c.execute('SELECT content_fingerprint,status_revision,allowed FROM rag_external_approvals WHERE document_id=?',(document['id'],)).fetchone()
  table=c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_status_state'").fetchone()
  state=c.execute('SELECT revision FROM document_status_state WHERE document_id=?',(document['id'],)).fetchone() if table else None
  revision=state['revision'] if state else 0
 return bool(row and row['allowed']==1 and row['content_fingerprint']==document['content_fingerprint'] and row['status_revision']==revision)

def set_consent(db_path,document_id,fingerprint,allowed):
 from security.data_domains import require_egress
 if allowed:require_egress('model',db_path)
 from datetime import datetime,timezone
 from integrations.embedding_client import EmbeddingSettings
 from retrieval.vector_cache import chunk_key, init_schema as init_vector_schema
 from persistence.storage import connect
 init_schema(db_path)
 document=get_document(db_path,document_id)
 if not document or document.get('source_kind')!='file' or not document.get('enabled'):
  raise ValueError('仅可授权当前启用的上传文件。')
 if document.get('content_fingerprint')!=fingerprint:
  raise ValueError('资料内容已变化，请刷新后重新授权。')
 try:
  with closing(connect(db_path)) as c,c:
   c.execute('BEGIN IMMEDIATE')
   state=c.execute('SELECT revision FROM document_status_state WHERE document_id=?',(document_id,)).fetchone()
   revision=state['revision'] if state else 0
   c.execute('INSERT INTO rag_external_approvals VALUES(?,?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET content_fingerprint=excluded.content_fingerprint,status_revision=excluded.status_revision,allowed=excluded.allowed,updated_at=excluded.updated_at',
    (document_id,fingerprint,revision,int(allowed),datetime.now(timezone.utc).isoformat()))
   rows=[dict(r) for r in c.execute('SELECT * FROM chunks WHERE document_id=?',(document_id,))]
  if not allowed and rows:
   init_vector_schema(db_path); namespace=EmbeddingSettings.load().namespace()
   with closing(connect(db_path)) as c,c:
    for row in rows: c.execute('DELETE FROM embedding_cache WHERE namespace=? AND kind=\'document\' AND cache_key=?',(namespace,chunk_key(row)))
 except Exception:
  raise
 return {'document_id':document_id,'allowed':allowed,'status_revision':revision}
