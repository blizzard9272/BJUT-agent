"""SQLite content-addressed vectors. No chunk-ID-only lookup, no network in read transactions."""
from contextlib import closing
from contextlib import nullcontext
from hashlib import sha256
import json
import re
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
    text = document['title']+'\n'+row['locator']+'\n'+row['context']+'\n'+row['body']
    # Public lecture OCR may contain a meeting access code. Keep originals local,
    # omit the complete credential line from the embedding input only.
    if re.search(r'(?i)\bID\s*[:：]\s*\d[\d\s-]{5,}', text):
        text = re.sub(r'(?im)password\s*[:：=][^\r\n]*', '会议口令已省略', text)
    return text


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
        from retrieval.cloud_input_cache import InputCache
        inputs = InputCache(db_path) if cloud and cloud.get('embedding') else None
        reused_inputs = 0
        try:
            with closing(connect(db_path)) as c,c:
                c.execute('''INSERT INTO embedding_index_state VALUES(?,?,?,NULL) ON CONFLICT(namespace)
                    DO UPDATE SET status=excluded.status,source_checksum=excluded.source_checksum,error=NULL''',(namespace,'building',source_checksum))
            from security.rag_consent import document_allowed
            from security.cloud_scope import allowed_document_ids
            cloud_ids=allowed_document_ids(db_path,documents,cfg=cloud) if cloud and cloud.get('embedding') else None
            # The bulk cloud scope already validates enabled documents and child
            # versions. Do not repeat policy/DB/original checks per document.
            allowed={ident:(ident in cloud_ids if cloud_ids is not None else document_allowed(db_path,document))
                     for ident,document in documents.items()}
            eligible_rows=[row for row in rows if allowed[row['document_id']]]
            missing=[]
            with closing(connect(db_path)) as c:
                for row in eligible_rows:
                    key=chunk_key(row)
                    text=chunk_text(row,documents[row['document_id']])
                    try:cached=read_vector(c,namespace,'document',key,settings.dimensions)
                    except EmbeddingError:cached=None
                    if cached is None and inputs is not None:
                        cached=inputs.get(namespace,text,settings.dimensions)
                        if cached is not None:
                            with closing(connect(db_path)) as binding,binding:store_vector(binding,namespace,'document',key,cached)
                            reused_inputs+=1
                    if cached is None:missing.append((key,text))
                    elif inputs is not None:inputs.put(namespace,text,cached,settings.dimensions)
            if inputs is not None:inputs.commit()
            binding_keys = {}
            for key, text in missing:binding_keys.setdefault(text, []).append(key)
            if inputs is not None:missing = [(keys[0], text) for text, keys in binding_keys.items()]
            calls,total=0,0
            pending=missing if max_batches is None else missing[:max_batches*10]
            pending_bindings = sum(len(binding_keys[text]) for _, text in pending) if inputs is not None else len(pending)
            remaining_bindings = sum(map(len, binding_keys.values())) - pending_bindings
            from security.cloud_embedding import document_build_scope
            build_scope = document_build_scope(db_path, source_checksum, settings) if pending and cloud and cloud.get('embedding') else nullcontext()
            with build_scope:
                for start in range(0,len(pending),10):
                    batch=pending[start:start+10]
                    reply=client.embed([text for _,text in batch],text_type='document')
                    if len(reply.vectors)!=len(batch):raise EmbeddingError('embedding_invalid_response')
                    vectors=[unit_vector(v.tolist() if isinstance(v,np.ndarray) else v,settings.dimensions) for v in reply.vectors]
                    if inputs is not None:
                        for (_,text),vector in zip(batch,vectors):inputs.put(namespace,text,vector,settings.dimensions)
                        inputs.commit()  # Retain known paid results even if publishing a version binding fails.
                    with closing(connect(db_path)) as c,c:
                        for (key,text),vector in zip(batch,vectors):
                            for binding in (binding_keys[text] if inputs is not None else [key]):
                                store_vector(c,namespace,'document',binding,vector)
                    calls+=1;total+=reply.usage.get('total_tokens',0)
            if len(pending)<len(missing):
                return {'status':'building','requests':calls,'total_tokens':total,
                        'embedded_chunks':pending_bindings,'remaining_chunks':remaining_bindings,
                        'reused_input_vectors':reused_inputs,
                        'skipped_unapproved_chunks':len(rows)-len(eligible_rows)}
            # A concurrent import/rebuild must never bless a different snapshot.
            with closing(connect(db_path)) as c,c:
                state=c.execute('SELECT status,checksum FROM retrieval_state WHERE id=1').fetchone()
                if not state or state['status']!='ready' or state['checksum']!=source_checksum:
                    raise EmbeddingError('embedding_source_changed')
                c.execute('UPDATE embedding_index_state SET status=?,error=NULL WHERE namespace=? AND source_checksum=?',('ready',namespace,source_checksum))
            return {'status':'ready','requests':calls,'total_tokens':total,'embedded_chunks':pending_bindings,
                    'reused_input_vectors':reused_inputs,
                    'skipped_unapproved_chunks':len(rows)-len(eligible_rows)}
        except (EmbeddingError,OSError,ValueError) as error:
            code=error.code if isinstance(error,EmbeddingError) else 'embedding_unavailable'
            with closing(connect(db_path)) as c,c:
                c.execute('UPDATE embedding_index_state SET status=?,error=? WHERE namespace=?',('failed',code,namespace))
            raise EmbeddingError(code) from None
        finally:
            if inputs is not None:inputs.close()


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
    if cloud and cloud.get('version') in (2,3):
        from security.cloud_embedding import validate_payload
        validate_payload(db_path,[query],'query',settings)
    with closing(connect(db_path)) as c:
        state=c.execute('SELECT * FROM embedding_index_state WHERE namespace=?',(namespace,)).fetchone()
        if not state or state['status']!='ready' or state['source_checksum']!=source_checksum:
            raise EmbeddingError('embedding_index_unavailable')
    # Resolve eligibility from the already verified enabled-document snapshot.
    from security.rag_consent import document_allowed
    from security.cloud_scope import allowed_document_ids
    with closing(connect(db_path)) as c:
        documents={r['id']:dict(r) for r in c.execute('SELECT * FROM documents')}
    eligible_rows=[]
    cloud_ids=allowed_document_ids(db_path,documents,cfg=cloud) if cloud and cloud.get('embedding') else None
    allowed={ident:(ident in cloud_ids if cloud_ids is not None else document_allowed(db_path,documents[ident]))
             for ident in documents}
    for row in rows:
        doc=documents.get(row['document_id'])
        if doc is not None and allowed[row['document_id']]: eligible_rows.append(row)
    from persistence.postgres_store import is_postgres
    pg=is_postgres(db_path)
    # PostgreSQL cosine_scores verifies every current key and the vector/cache
    # binding in one SQL join. Avoid thousands of redundant JSON-vector reads.
    if not pg:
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
