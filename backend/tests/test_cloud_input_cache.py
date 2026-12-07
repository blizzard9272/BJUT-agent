"""Changed document bindings reuse identical cloud input without a paid repeat."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import numpy as np

from retrieval import vector_cache
from retrieval.cloud_input_cache import InputCache


def test_cloud_input_cache_binds_text_namespace_dimensions_and_checksum(tmp_path):
    target=tmp_path/'synthetic.sqlite3'
    cache=InputCache(target);v=np.zeros(64,dtype=np.float32);v[0]=1
    try:
        cache.put('model-v1','exact input',v,64);cache.commit()
        assert np.array_equal(cache.get('model-v1','exact input',64),v)
        assert cache.get('model-v2','exact input',64) is None
        assert cache.get('model-v1','changed input',64) is None
        assert cache.get('model-v1','exact input',128) is None
        cache.connection.execute("UPDATE vectors SET checksum='corrupt'");cache.commit()
        assert cache.get('model-v1','exact input',64) is None
    finally:cache.close()


def test_cloud_build_rebinds_versions_and_deduplicates_input(tmp_path,monkeypatch):
    from security import cloud_scope,cloud_embedding
    from persistence import storage
    target=tmp_path/'synthetic.sqlite3'
    def connect(_):
        c=sqlite3.connect(target);c.row_factory=sqlite3.Row;return c
    monkeypatch.setattr(vector_cache,'connect',connect)
    monkeypatch.setattr(storage,'connect',connect)
    # A nonempty synthetic embedding spec selects the real cloud input-cache path.
    monkeypatch.setattr(cloud_scope,'configuration',lambda _: {'embedding':{'provider':'bailian'},'version':3})
    monkeypatch.setattr(cloud_scope,'allowed_document_ids',lambda t,docs,**kw:set(docs))
    @contextmanager
    def scope(*args):yield
    monkeypatch.setattr(cloud_embedding,'document_build_scope',scope)
    with connect(target) as c:c.execute('CREATE TABLE retrieval_state(id INTEGER PRIMARY KEY,status TEXT,checksum TEXT)');c.execute("INSERT INTO retrieval_state VALUES(1,'ready','snapshot')")
    calls=[]
    settings=SimpleNamespace(namespace=lambda:'synthetic-cloud-model-1024-input-v2',dimensions=64,validate=lambda:None)
    def embed(texts,*,text_type):
        calls.append(list(texts));v=np.zeros(64);v[0]=1
        return SimpleNamespace(vectors=[v for _ in texts],usage={'total_tokens':len(texts)})
    client=SimpleNamespace(settings=settings,embed=embed)
    docs={1:{'title':'Synthetic title'}}
    def row(cid,fp,body):return {'id':cid,'document_id':1,'document_fingerprint':fp,'body':body,'context':'','locator':'same paragraph','page_number':None}
    first=vector_cache.sync_index(target,[row(1,'old','same input'),row(2,'old','same input')],docs,'snapshot',client)
    assert len(calls)==1 and len(calls[0])==1 and first['embedded_chunks']==2
    second=vector_cache.sync_index(target,[row(3,'new','same input')],docs,'snapshot',client)
    assert len(calls)==1 and second['requests']==0 and second['reused_input_vectors']==1
    third=vector_cache.sync_index(target,[row(4,'new','changed input')],docs,'snapshot',client)
    assert len(calls)==2 and third['requests']==1
