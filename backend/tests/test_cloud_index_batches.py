"""Synthetic cache checkpoint validation; no provider traffic."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from ingestion.ingestion import DocumentInput, import_documents
from retrieval.search import build_index, load_snapshot
from retrieval.vector_cache import sync_index
from persistence.storage import connect
from test_embedding import FakeEmbedding


def test_partial_batches_resume_from_persistent_cache():
    with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'data') as temp:
        db=Path(temp)/'batch.sqlite3'
        docs=[DocumentInput.model_validate({'title':f'合成资料{i}',
             'url':f'https://www.bjut.edu.cn/synthetic-{i}',
             'published_at':'2026-11-04','body':f'合成正文编号{i}，用于索引断点验证。'}) for i in range(23)]
        import_documents(docs,db)
        build_index(db)
        state,documents,rows,_=load_snapshot(db)
        fake=FakeEmbedding()
        with patch('security.data_domains.require_egress'), patch('security.cloud_scope.configuration',return_value=None), \
             patch('security.rag_consent.document_allowed',return_value=True):
            first=sync_index(db,rows,documents,state['checksum'],fake,max_batches=1)
            assert first['status']=='building' and first['embedded_chunks']==10 and first['remaining_chunks']==13
            with closing(connect(db)) as c:
                assert c.execute('SELECT status FROM embedding_index_state').fetchone()['status']=='building'
            restarted=FakeEmbedding()
            second=sync_index(db,rows,documents,state['checksum'],restarted,max_batches=1)
            assert second['status']=='building' and second['remaining_chunks']==3
            final=sync_index(db,rows,documents,state['checksum'],restarted,max_batches=1)
            assert final['status']=='ready' and final['embedded_chunks']==3
            repeat=sync_index(db,rows,documents,state['checksum'],restarted,max_batches=1)
            assert repeat['requests']==0 and len(fake.calls)==1 and len(restarted.calls)==2
            with pytest.raises(ValueError):sync_index(db,rows,documents,state['checksum'],fake,max_batches=0)
