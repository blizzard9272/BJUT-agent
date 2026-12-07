"""Provider switching with synthetic inputs only; no service/database/provider calls."""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from integrations import embedding_client
from integrations.embedding_client import EmbeddingError
from retrieval import evidence_retrieval as retrieval, cloud_retrieval
from security import cloud_embedding, cloud_scope


@pytest.fixture
def private_env(tmp_path, monkeypatch):
    path = tmp_path / '.env'
    path.write_text('BJUT_DENSE_PROVIDER=bailian\nBJUT_EMBEDDING_ENABLED=true\n'
                    'BJUT_EMBEDDING_API_KEY=synthetic-embedding-key\n'
                    'DASHSCOPE_API_KEY=synthetic-shared-key\n', encoding='utf-8')
    monkeypatch.setattr(embedding_client, 'ENV_FILE', path)
    for key in ('BJUT_DENSE_PROVIDER', 'BJUT_EMBEDDING_ENABLED', 'BJUT_EMBEDDING_API_KEY',
                'BJUT_EMBEDDING_DIMENSIONS', 'BJUT_EMBEDDING_MODEL', 'DASHSCOPE_API_KEY'):
        monkeypatch.delenv(key, raising=False)
    return path


def test_same_env_selects_provider_and_keeps_secret_out_of_repr(private_env, monkeypatch):
    assert embedding_client.dense_provider() == 'bailian'
    settings = embedding_client.EmbeddingSettings.load()
    assert settings.api_key == 'synthetic-embedding-key'
    assert settings.enabled and settings.model == 'text-embedding-v4'
    assert 'synthetic' not in repr(settings)
    monkeypatch.setenv('BJUT_DENSE_PROVIDER', 'local')
    assert embedding_client.dense_provider() == 'local'
    monkeypatch.setenv('BJUT_DENSE_PROVIDER', 'unknown')
    with pytest.raises(EmbeddingError, match='embedding_provider_invalid'):
        embedding_client.dense_provider()


def test_cloud_settings_use_embedding_key_and_enforce_policy_identity(private_env, monkeypatch):
    emb = {'provider': 'bailian', 'model': 'text-embedding-v4', 'dimensions': 1024,
           'base_url': 'https://dashscope.aliyuncs.com/api/v1', 'region': 'cn-beijing'}
    monkeypatch.setattr(cloud_embedding, 'configuration', lambda _: {'embedding': emb, 'space_id': 'synthetic'})
    monkeypatch.setattr(cloud_scope, 'material_scope', lambda _: 'library')
    monkeypatch.setattr(cloud_scope, 'settings', lambda _: pytest.fail('must use embedding credential'))
    settings = cloud_embedding.settings_for('synthetic-target')
    assert settings.api_key == 'synthetic-embedding-key'
    assert settings.space_id == 'synthetic' and settings.source_scope
    monkeypatch.setenv('BJUT_EMBEDDING_DIMENSIONS', '768')
    with pytest.raises(EmbeddingError, match='embedding_scope_mismatch'):
        cloud_embedding.settings_for('synthetic-target')


def test_shared_dashscope_key_is_reused_when_no_dedicated_key(private_env):
    text = private_env.read_text('utf-8').replace('BJUT_EMBEDDING_API_KEY=synthetic-embedding-key\n', '')
    private_env.write_text(text, encoding='utf-8')
    assert embedding_client.EmbeddingSettings.load().api_key == 'synthetic-shared-key'


def test_cloud_chunk_ranking_preserves_scope_and_original_query(private_env, monkeypatch):
    client = object()
    monkeypatch.setattr(cloud_embedding, 'client_for', lambda target: client)
    from retrieval import vector_cache
    def scores(query, target, rows, checksum, supplied):
        assert (query, target, checksum, supplied) == ('合成问题', 'synthetic-target', 'snapshot', client)
        return {1: .5, 2: .9, 999: 1.0}, {}
    monkeypatch.setattr(vector_cache, 'semantic_scores', scores)
    ranked, error = retrieval._cloud_dense('合成问题', [{'id': 1}, {'id': 2}], {'checksum': 'snapshot'}, 'synthetic-target')
    assert ranked == [2, 1] and error is None
    assert retrieval._cloud_dense('合成问题', [], {}, None) == ([], 'embedding_scope_missing')


def test_cloud_storage_failure_is_sanitized(private_env, monkeypatch):
    import sqlite3
    from retrieval import vector_cache
    monkeypatch.setattr(cloud_embedding, 'client_for', lambda _: object())
    def failed(*args):
        raise sqlite3.OperationalError('synthetic-private-storage-detail')
    monkeypatch.setattr(vector_cache, 'semantic_scores', failed)
    assert retrieval._cloud_dense('合成问题', [], {'checksum': 'snapshot'}, 'synthetic-target') == ([], 'embedding_unavailable')


@pytest.mark.parametrize('code', ['cloud_batch_budget_exhausted', 'embedding_index_unavailable',
                                 'cloud_batch_authorization_required'])
def test_cloud_failure_falls_back_to_bm25_without_local_or_unscoped_send(private_env, monkeypatch, code):
    def denied(_):
        raise EmbeddingError(code)
    monkeypatch.setattr(cloud_embedding, 'client_for', denied)
    monkeypatch.setattr(retrieval, '_lexical', lambda *args, **kwargs: [1])
    monkeypatch.setattr(retrieval, '_dense', lambda *args: pytest.fail('local route must not run'))
    ranked, metadata = retrieval.recall('合成问题', {}, [{'id': 1}], {'checksum': 'snapshot'}, [1], {}, target='synthetic-target')
    assert [cid for cid, score in ranked] == [1]
    assert metadata['mode'] == 'bm25_chunk'
    assert metadata['embedding_error'] == code
    assert metadata['embedding_provider'] == 'bailian'


def test_cloud_preparation_never_writes_loopback_index(private_env, monkeypatch):
    from retrieval import index_maintenance
    @contextmanager
    def lock(_):
        yield
    receipts = []
    monkeypatch.setattr(index_maintenance, 'maintenance_lock', lock)
    monkeypatch.setattr(index_maintenance, 'write_status', lambda *a, **kw: receipts.append(kw))
    monkeypatch.setattr(cloud_retrieval, 'prepare_index', lambda _: {'status': 'ready', 'requests': 1})
    monkeypatch.setattr(retrieval, '_prepare_index', lambda *a, **kw: pytest.fail('local builder must not run'))
    assert retrieval.prepare_index('synthetic-target')['provider'] == 'bailian'
    assert receipts[-1]['status'] == 'ready'


def test_cloud_status_cannot_inherit_readiness_from_local_npz(private_env, monkeypatch):
    monkeypatch.setattr(cloud_retrieval, 'client_for', lambda _: SimpleNamespace(settings=SimpleNamespace(namespace=lambda: 'cloud-only')))
    # closing() uses close(), so provide an explicit synthetic close method.
    monkeypatch.setattr(cloud_retrieval, 'connect', lambda _: SimpleNamespace(
        close=lambda: None, execute=lambda *args: SimpleNamespace(fetchone=lambda: None)))
    result = cloud_retrieval.index_status('synthetic-target', {'checksum': 'snapshot'})
    assert result['status'] == 'degraded' and result['reason'] == 'embedding_index_unavailable'
