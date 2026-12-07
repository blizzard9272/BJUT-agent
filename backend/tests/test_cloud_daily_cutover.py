"""Synthetic policy and bulk-build checks; no provider or real database access."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from integrations.embedding_client import EmbeddingError
from security import cloud_embedding, cloud_scope


def test_meeting_codes_are_omitted_without_changing_original_source():
    from retrieval.vector_cache import chunk_text
    from security.credential_payload import check
    row = {'locator': 'synthetic', 'context': '', 'body': 'Meeting ID:123 456 7890\nPassword:synthetic-passcode\nDate:2026-12-02'}
    text = chunk_text(row, {'title': 'Synthetic public lecture'})
    assert 'synthetic-passcode' not in text and 'Date:2026-12-02' in text
    assert 'synthetic-passcode' in row['body']
    check(text)
    joined = dict(row, body='Meeting ID:123 456 7890Password:synthetic-passcode')
    assert 'synthetic-passcode' not in chunk_text(joined, {'title': 'Synthetic'})


def policy(target):
    return {'version': 3, 'material_scope': 'library', 'deployment': 'managed_local', 'target': str(target),
        'data_class': 'explicit_authorized', 'documents': {}, 'space_id': 'synthetic', 'nonce': 'synthetic',
        'batch_id': 'SYNTHETIC', 'policy_revision': 1, 'model': 'deepseek-v4.1-flash',
        'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1', 'region': 'cn-beijing',
        'embedding': {'provider': 'bailian', 'model': 'text-embedding-v4', 'dimensions': 1024,
            'region': 'cn-beijing', 'base_url': 'https://dashscope.aliyuncs.com/api/v1'},
        'purposes': {k: True for k in ('document', 'query', 'context', 'history')},
        'input_yuan_per_million': '9', 'output_yuan_per_million': '27', 'max_calls': None,
        'budget_mode': 'account_balance',
        'batch_limits': {k: None for k in ('max_embedding_requests', 'max_embedding_items', 'max_embedding_token_upper_bound', 'max_cost_yuan')}}


def test_account_budget_requires_explicit_managed_library_mode(tmp_path):
    target = tmp_path / 'synthetic'
    cfg = policy(target)
    cloud_scope.validate_policy_shape(cfg, target, managed=True)
    for field, value in [('budget_mode', 'bounded'), ('budget_mode', 'unknown'), ('version', 2), ('material_scope', 'named')]:
        modified = deepcopy(cfg); modified[field] = value
        with pytest.raises((ValueError, TypeError)):
            cloud_scope.validate_policy_shape(modified, target, managed=True)
    finite = deepcopy(cfg);finite.pop('budget_mode');finite['max_calls'] = 80
    finite['batch_limits'] = dict(max_embedding_requests=0, max_embedding_items=0, max_embedding_token_upper_bound=0, max_cost_yuan='1')
    cloud_scope.validate_policy_shape(finite, target, managed=True)
    assert cloud_embedding.authorization_hash(cfg) != cloud_embedding.authorization_hash(dict(cfg, budget_mode='bounded'))


def test_verified_bulk_scope_rechecks_source_and_exact_payload(monkeypatch, tmp_path):
    from persistence import storage
    from retrieval import search
    target = tmp_path / 'synthetic';cfg = policy(target)
    settings = SimpleNamespace(namespace=lambda: 'namespace', api_key='synthetic-safe-key')
    doc = {'id': 1, 'content_fingerprint': 'current', 'enabled': True}
    state = {'status': 'ready', 'checksum': 'current'}
    class Connection:
        def close(self):pass
        def execute(self, sql, args=None):
            if 'retrieval_state' in sql:return SimpleNamespace(fetchone=lambda: state)
            return [doc]
    monkeypatch.setattr(storage, 'connect', lambda _: Connection())
    monkeypatch.setattr(search, 'source_fingerprint', lambda doc, target: doc['content_fingerprint'])
    monkeypatch.setattr(cloud_scope, 'document_allowed', lambda *a, **k: True)
    build = {'target': str(target.resolve()), 'policy_hash': cloud_embedding.authorization_hash(cfg),
        'namespace': 'namespace', 'checksum': 'current', 'documents': {1: dict(doc)}, 'inputs': {'verified text': {1}}}
    assert cloud_embedding.validate_build_batch(target, ['verified text'], settings, cfg, build) == cfg
    with pytest.raises(EmbeddingError, match='embedding_material_denied'):
        cloud_embedding.validate_build_batch(target, ['unapproved text'], settings, cfg, build)
    state['checksum'] = 'changed'
    with pytest.raises(EmbeddingError, match='embedding_source_changed'):
        cloud_embedding.validate_build_batch(target, ['verified text'], settings, cfg, build)
    state['checksum'] = 'current';doc['content_fingerprint'] = 'changed'
    with pytest.raises(EmbeddingError, match='embedding_source_changed'):
        cloud_embedding.validate_build_batch(target, ['verified text'], settings, cfg, build)


def test_explicit_retry_is_bound_to_exact_payload_and_retains_distinct_attempt(tmp_path):
    target = tmp_path / 'synthetic';cfg = policy(target);original = 'a' * 64
    assert cloud_embedding.authorized_attempt_hash(target, cfg, original) == original
    grant = {'target': str(target.resolve()), 'payload_hash': original, 'policy_hash': cloud_embedding.authorization_hash(cfg),
             'approval_ref': 'SYNTHETIC_USER_APPROVAL'}
    token = cloud_embedding.retry_authorization.set(grant)
    try:
        retried = cloud_embedding.authorized_attempt_hash(target, cfg, original)
        assert retried != original and len(retried) == 64
        with pytest.raises(EmbeddingError, match='embedding_retry_approval_required'):
            cloud_embedding.authorized_attempt_hash(target, cfg, 'different-payload')
    finally:
        cloud_embedding.retry_authorization.reset(token)
