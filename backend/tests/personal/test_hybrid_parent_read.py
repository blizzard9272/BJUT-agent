"""No-network checks for the personal hybrid/full-parent contracts."""
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]

from retrieval import hybrid_search
from integrations import local_retrieval
from agent import section_read
from integrations.llm_client import ModelError


def test_grouped_units_remove_duplicate_titles_but_preserve_original_base_and_page():
    doc = {'id': 1, 'title': '合成竞赛通知', 'content_fingerprint': 'version-one'}
    rows = [{'id': i, 'document_id': 1, 'page_number': page, 'body': text}
            for i, (page, text) in enumerate([(1, doc['title']), (1, doc['title']),
                (1, '报名时间：11月2日至13日。'), (1, '仅限2025级。'), (3, '奖项设置：一等奖15%。')], 1)]
    units = hybrid_search.units_for({1: doc}, rows)
    assert len(units) == 2
    assert units[0]['text'].count(doc['title']) == 1
    assert '报名时间' in units[0]['text'] and '仅限2025级' in units[0]['text']
    assert units[0]['base']['id'] == 3
    assert units[1]['base']['page_number'] == 3
    changed = hybrid_search.units_for({1: dict(doc, content_fingerprint='version-two')}, rows)
    assert units[0]['key'] != changed[0]['key']


def test_rrf_combines_rankings_and_deduplicates_overlap():
    indices, scores = hybrid_search.fuse([4, 2, 9], [2, 1, 4])
    assert indices[0] == 2
    assert set(indices) == {1, 2, 4, 9}
    assert scores[2] > scores[9]


def prepare_parent(monkeypatch, body, pages=None):
    from retrieval import search as retrieval
    from persistence import storage
    doc = {'id': 17, 'title': '合成通知', 'body': body, 'enabled': 1,
           'content_fingerprint': 'current', 'pages_json': json.dumps(pages) if pages else None}
    base = {'document_id': 17, 'chunk_id': 99, 'score': 1, 'status_revision': 0}
    rows = [{'document_id': 17, 'page_number': p['page_number'] if pages else None, 'id': i}
            for i, p in enumerate(pages or [{}])]
    monkeypatch.setattr(retrieval, 'load_snapshot', lambda _: ({}, {}, rows, []))
    monkeypatch.setattr(storage, 'get_document', lambda *_: dict(doc))
    monkeypatch.setattr(retrieval, 'make_hit', lambda row, *_: dict(base, page_number=row['page_number']))
    monkeypatch.setattr(section_read, 'read_best_candidate', lambda *_: {
        'document_id': 17, 'title': doc['title'], 'body_sha256': section_read.body_sha256(body),
        'content_fingerprint': 'current', 'status_revision': 0})
    monkeypatch.setattr(section_read, 'validate_read', lambda *_: None)
    return {'base': ('L1', base)}


def test_ordinary_question_gets_the_whole_short_document_without_trigger(monkeypatch):
    body = '合成竞赛通知\n\n报名时间11月2日至13日。\n\n2-3人组队。\n\n一等奖15%。'
    local = prepare_parent(monkeypatch, body)
    assert not section_read.needs_complete_read('告诉我本科生科技竞赛的相关信息')
    reads = section_read.read_documents('告诉我本科生科技竞赛的相关信息', local, object())
    assert len(reads) == 1
    assert reads['L1']['excerpt'] == body
    assert reads['L1']['strategy'] == 'whole_document'


def test_long_document_batches_cover_every_character_without_silent_truncation(monkeypatch):
    body = ('第一部分，说明事项。\n\n' * 400) + '最后一段：报名截止12月7日。'
    local = prepare_parent(monkeypatch, body)
    reads = section_read.read_documents('报名是什么时候', local, object())
    assert len(reads) > 1
    assert ''.join(read['excerpt'] for read in reads.values()) == body
    assert list(reads.values())[-1]['excerpt'].endswith('报名截止12月7日。')


def test_full_pdf_keeps_each_physical_page_citation(monkeypatch):
    pages = [{'page_number': 1, 'body': '第一页合成说明。'}, {'page_number': 2, 'body': ''},
             {'page_number': 3, 'body': '第三页合成报名时间。'}]
    body = '\n\n'.join(p['body'] for p in pages if p['body'])
    local = prepare_parent(monkeypatch, body, pages)
    reads = section_read.read_documents('报名时间', local, object())
    assert [r['page_number'] for r in reads.values()] == [1, 3]
    assert all(r['_base_hit']['page_number'] == r['page_number'] for r in reads.values())


def test_reranker_rejects_missing_or_duplicate_candidate_scores(monkeypatch):
    monkeypatch.setattr(local_retrieval, 'request', lambda *_: {'results': [
        {'index': 0, 'relevance_score': 0.9}, {'index': 0, 'relevance_score': 0.8}]})
    with pytest.raises(ModelError, match='local_reranker_invalid_response'):
        local_retrieval.rerank(object(), 'question', ['one', 'two'])


def test_ambiguous_started_inference_does_not_resend(monkeypatch):
    monkeypatch.setattr(local_retrieval, 'require_personal', lambda *_: None)
    monkeypatch.setattr(local_retrieval, 'configuration', lambda: {'models': {local_retrieval.EMBED_MODEL: 'digest'}})
    monkeypatch.setattr(local_retrieval, 'read_cache', lambda *_: {'status': 'started', 'attempt': 1})
    with pytest.raises(ModelError, match='local_retrieval_uncertain'):
        local_retrieval.request(object(), '/api/embed', {'model': local_retrieval.EMBED_MODEL})


def test_inference_model_digest_is_part_of_embedding_namespace(monkeypatch):
    monkeypatch.setattr(local_retrieval, 'configuration', lambda: {'models': {local_retrieval.EMBED_MODEL: 'digest-one'}})
    one = local_retrieval.namespace()
    monkeypatch.setattr(local_retrieval, 'configuration', lambda: {'models': {local_retrieval.EMBED_MODEL: 'digest-two'}})
    assert one != local_retrieval.namespace()
    assert 'bailian' not in one
