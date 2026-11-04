"""SQL-executed exact cosine; JSON is kept only for cache audit/recovery."""
from sqlalchemy import Table, Column, MetaData, Text, select, and_, literal
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.exc import SQLAlchemyError
from integrations.embedding_client import EmbeddingError, unit_vector
from persistence.postgres_store import engine_for

metadata = MetaData()
vectors = Table('p1_vectors', metadata,
    Column('namespace', Text), Column('kind', Text), Column('cache_key', Text),
    Column('raw_vector_json', Text), Column('cache_checksum', Text), Column('embedding', VECTOR(1024)))
cache = Table('embedding_cache', metadata,
    Column('namespace', Text), Column('kind', Text), Column('cache_key', Text),
    Column('vector_json', Text), Column('checksum', Text))


def save_vector(c, namespace, kind, key, raw_json, checksum, vector):
    import json
    model=json.loads(namespace)
    if model[0:3]!=['bailian-dense-v1','text-embedding-v4',1024]:
        raise EmbeddingError('embedding_config_invalid')
    # pgvector's text adapter binds through psycopg in the caller's transaction.
    from pgvector import Vector
    value=Vector(unit_vector(vector.tolist(),1024)).to_text()
    c.execute('''INSERT INTO p1_vectors(namespace,kind,cache_key,raw_vector_json,cache_checksum,embedding)
        VALUES(?,?,?,?,?,?::vector) ON CONFLICT(namespace,kind,cache_key) DO UPDATE SET
        raw_vector_json=excluded.raw_vector_json,cache_checksum=excluded.cache_checksum,embedding=excluded.embedding''',
        (namespace,kind,key,raw_json,checksum,value))


def cosine_scores(path, namespace, rows, query, source_checksum):
    from security.data_domains import assert_target
    assert_target(path)
    from retrieval.vector_cache import chunk_key
    keys={chunk_key(r):r['id'] for r in rows}
    engine=engine_for(str(path.resolve()))
    join=vectors.join(cache,and_(vectors.c.namespace==cache.c.namespace,
        vectors.c.kind==cache.c.kind,vectors.c.cache_key==cache.c.cache_key))
    statement=(select(vectors.c.cache_key,(literal(1.0)-vectors.c.embedding.cosine_distance(query.tolist())).label('score'))
        .select_from(join).where(vectors.c.namespace==namespace,vectors.c.kind=='document',
        vectors.c.cache_key.in_(keys),vectors.c.raw_vector_json==cache.c.vector_json,
        vectors.c.cache_checksum==cache.c.checksum).order_by(vectors.c.embedding.cosine_distance(query.tolist()),vectors.c.cache_key))
    try:
        with engine.connect() as c:
            state=c.exec_driver_sql('SELECT status,source_checksum FROM embedding_index_state WHERE namespace=%s',(namespace,)).first()
            if not state or state[0]!='ready' or state[1]!=source_checksum:
                raise EmbeddingError('embedding_index_unavailable')
            found=c.execute(statement).all()
    except SQLAlchemyError:
        raise EmbeddingError('embedding_storage_unavailable') from None
    if len(found)!=len(keys):raise EmbeddingError('embedding_index_incomplete')
    return {keys[key]:float(score) for key,score in found}
