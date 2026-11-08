"""SQLite content-addressed vectors. No chunk-ID-only lookup, no network in read transactions."""
from contextlib import closing
from hashlib import sha256
import json
from threading import RLock

import numpy as np

from integrations.embedding_client import EmbeddingClient, EmbeddingError, unit_vector
from persistence.storage import connect

LOCK = RLock()  # Coalesce same-process concurrent query/index misses without holding SQLite locks over HTTP.


def retain_version_vectors(target):
    """Experimental cloud namespaces retain immutable old versions for rollback/audit.

    Stale index state and exact fingerprint keys still make them unsearchable as
    current evidence. Local deployments keep their existing invalidation policy.
    """
    from security.cloud_scope import configuration
    cloud=configuration(target)
    return bool(cloud and cloud.get('version')==2)


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode('utf-8')).hexdigest()


def init_schema(db_path):
    from persistence.postgres_store import is_postgres, assert_schema
    if is_postgres(db_path):
        assert_schema(db_path)
        return
    with closing(connect(db_path)) as c,c:
        c.execute('''CREATE TABLE IF NOT EXISTS embedding_cache (
            namespace TEXT NOT NULL, kind TEXT NOT NULL, cache_key TEXT NOT NULL,
            vector_json TEXT NOT NULL, checksum TEXT NOT NULL,
            PRIMARY KEY(namespace,kind,cache_key))''')
        c.execute('''CREATE TABLE IF NOT EXISTS embedding_index_state (
            namespace TEXT PRIMARY KEY, status TEXT NOT NULL, source_checksum TEXT, error TEXT)''')


def chunk_key(row):
    return digest([row.get(k) for k in ('document_id','document_fingerprint','body','context','locator','page_number')])


def chunk_text(row, document):
    return document['title']+'\n'+row['locator']+'\n'+row['context']+'\n'+row['body']


def read_vector(c, namespace, kind, key, dimensions):
    row=c.execute('SELECT vector_json,checksum FROM embedding_cache WHERE namespace=? AND kind=? AND cache_key=?',
                  (namespace,kind,key)).fetchone()
    if row is None:return None
    if digest([namespace,kind,key,row['vector_json']])!=row['checksum']:
        raise EmbeddingError('embedding_cache_invalid')
    try:return unit_vector(json.loads(row['vector_json']),dimensions)
    except (ValueError,TypeError):raise EmbeddingError('embedding_cache_invalid') from None


def store_vector(c, namespace, kind, key, vector):
    value=json.dumps(vector.tolist(),separators=(',',':'),allow_nan=False)
    c.execute('''INSERT INTO embedding_cache VALUES(?,?,?,?,?) ON CONFLICT(namespace,kind,cache_key)
              DO UPDATE SET vector_json=excluded.vector_json,checksum=excluded.checksum''',
              (namespace,kind,key,value,digest([namespace,kind,key,value])))
    if getattr(c,'dialect',None)=='postgresql':
        from persistence.postgres_vectors import save_vector
        save_vector(c,namespace,kind,key,value,digest([namespace,kind,key,value]),vector)


def sync_index(db_path, rows, documents, source_checksum, client=None, *, max_batches=None):
    """Keep successful bounded batches for retry; only complete snapshots are semantic-searchable."""
    if max_batches is not None and (type(max_batches) is not int or max_batches < 1):
        raise ValueError('max_batches must be a positive integer')
    from security.data_domains import require_egress
    from security.cloud_scope import configuration
    cloud=configuration(db_path)
    if not (cloud and cloud.get('embedding')):require_egress('embedding_document', db_path)
    client=client or EmbeddingClient()
    settings=client.settings
    settings.validate()
    namespace=settings.namespace()
    init_schema(db_path)
    with LOCK:
        try:
            with closing(connect(db_path)) as c,c:
                c.execute('''INSERT INTO embedding_index_state VALUES(?,?,?,NULL) ON CONFLICT(namespace)
                    DO UPDATE SET status=excluded.status,source_checksum=excluded.source_checksum,error=NULL''',(namespace,'building',source_checksum))
            from security.rag_consent import document_allowed
            allowed={ident:(not (cloud and cloud.get('embedding')) or str(ident) in cloud['documents'])
                     and document_allowed(db_path,document) for ident,document in documents.items()}
            eligible_rows=[row for row in rows if allowed[row['document_id']]]
            missing=[]
            with closing(connect(db_path)) as c:
                for row in eligible_rows:
                    key=chunk_key(row)
                    try:cached=read_vector(c,namespace,'document',key,settings.dimensions)
                    except EmbeddingError:cached=None
                    if cached is None:missing.append((key,chunk_text(row,documents[row['document_id']])))
            calls,total=0,0
            pending=missing if max_batches is None else missing[:max_batches*10]
            for start in range(0,len(pending),10):
                batch=pending[start:start+10]
                reply=client.embed([text for _,text in batch],text_type='document')
                if len(reply.vectors)!=len(batch):raise EmbeddingError('embedding_invalid_response')
                vectors=[unit_vector(v.tolist() if isinstance(v,np.ndarray) else v,settings.dimensions) for v in reply.vectors]
                with closing(connect(db_path)) as c,c:
                    for (key,_),vector in zip(batch,vectors):store_vector(c,namespace,'document',key,vector)
                calls+=1;total+=reply.usage.get('total_tokens',0)
            if len(pending)<len(missing):
                return {'status':'building','requests':calls,'total_tokens':total,
                        'embedded_chunks':len(pending),'remaining_chunks':len(missing)-len(pending),
                        'skipped_unapproved_chunks':len(rows)-len(eligible_rows)}
            # A concurrent import/rebuild must never bless a different snapshot.
            with closing(connect(db_path)) as c,c:
                state=c.execute('SELECT status,checksum FROM retrieval_state WHERE id=1').fetchone()
                if not state or state['status']!='ready' or state['checksum']!=source_checksum:
                    raise EmbeddingError('embedding_source_changed')
                c.execute('UPDATE embedding_index_state SET status=?,error=NULL WHERE namespace=? AND source_checksum=?',('ready',namespace,source_checksum))
            return {'status':'ready','requests':calls,'total_tokens':total,'embedded_chunks':len(missing),
                    'skipped_unapproved_chunks':len(rows)-len(eligible_rows)}
        except (EmbeddingError,OSError,ValueError) as error:
            code=error.code if isinstance(error,EmbeddingError) else 'embedding_unavailable'
            with closing(connect(db_path)) as c,c:
                c.execute('UPDATE embedding_index_state SET status=?,error=? WHERE namespace=?',('failed',code,namespace))
            raise EmbeddingError(code) from None


def semantic_scores(query, db_path, rows, source_checksum, client=None):
    from security.data_domains import require_egress
    from security.cloud_scope import configuration
    cloud=configuration(db_path)
    if not (cloud and cloud.get('embedding')):require_egress('embedding_query', db_path)
    client=client or EmbeddingClient()
    settings=client.settings
    settings.validate()
    namespace=settings.namespace()
    init_schema(db_path)
    # Require both complete state and every exact binding; invalid source checks happen upstream first.
    if cloud and cloud.get('version')==2:
        from security.cloud_embedding import validate_payload
        validate_payload(db_path,[query],'query',settings)
    with closing(connect(db_path)) as c:
        state=c.execute('SELECT * FROM embedding_index_state WHERE namespace=?',(namespace,)).fetchone()
        if not state or state['status']!='ready' or state['source_checksum']!=source_checksum:
            raise EmbeddingError('embedding_index_unavailable')
    # Resolve eligibility from the already verified enabled-document snapshot.
    from security.rag_consent import document_allowed
    with closing(connect(db_path)) as c:
        documents={r['id']:dict(r) for r in c.execute('SELECT * FROM documents')}
    eligible_rows=[]
    allowed={ident:(not (cloud and cloud.get('embedding')) or str(ident) in cloud['documents'])
             and document_allowed(db_path,document) for ident,document in documents.items()}
    for row in rows:
        doc=documents.get(row['document_id'])
        if doc is not None and allowed[row['document_id']]: eligible_rows.append(row)
    from persistence.postgres_store import is_postgres
    pg=is_postgres(db_path)
    if not pg or (cloud and cloud.get('embedding')):
        with closing(connect(db_path)) as c:
            vectors=[read_vector(c,namespace,'document',chunk_key(r),settings.dimensions) for r in eligible_rows]
        if any(v is None for v in vectors):raise EmbeddingError('embedding_index_incomplete')
    if not eligible_rows:return {},{'query_cached':True,'requests':0,'total_tokens':0,'semantic_documents':0}
    key=digest(['query',query])  # Full original question, including unknown words/years/negations.
    with LOCK:
        with closing(connect(db_path)) as c:
            q=read_vector(c,namespace,'query',key,settings.dimensions)
        cached=q is not None
        usage={}
        if q is None:
            reply=client.embed([query],text_type='query')
            if len(reply.vectors)!=1:raise EmbeddingError('embedding_invalid_response')
            raw=reply.vectors[0]
            q=unit_vector(raw.tolist() if isinstance(raw,np.ndarray) else raw,settings.dimensions)
            usage=reply.usage
            with closing(connect(db_path)) as c,c:store_vector(c,namespace,'query',key,q)
    if pg:
        from persistence.postgres_vectors import cosine_scores
        scores=cosine_scores(db_path,namespace,eligible_rows,q,source_checksum)
    else:
        scores={r['id']:float(s) for r,s in zip(eligible_rows,np.stack(vectors) @ q)}
    return scores, {'query_cached':cached,'requests':0 if cached else 1,'total_tokens':usage.get('total_tokens',0),'semantic_documents':len(eligible_rows),
                    'executor':'pgvector-exact-cosine' if pg else 'numpy'}
