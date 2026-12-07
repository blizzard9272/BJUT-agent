"""Evidence must survive inconclusive lexical hints without inventing coverage."""
import json
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import AIMessage
from agent import answer_pack, cloud_intent, evidence_context, rag_graph


def record(key, title, text):
    return {'key': key, 'source_kind': 'public_web', 'source_identity': title,
            'version_or_url': 'https://www.bjut.edu.cn/example.htm', 'locator': 'p1', 'excerpt': text}


def pack(rows, *, query='学校举办过青少年科技节吗？', subject='青少年科技节活动', items=None, config=None):
    payload = {'question': query, 'asked_items': items or ['活动名称', '活动内容'], 'conflicts': []}
    return evidence_context.pack('test-model', config or {}, 'test prompt', payload, subject, rows, summary=False)


def test_unmatched_abstract_items_keep_original_for_model_review():
    text = '11月8日，学校举办青少年科技节，组织创新展示和机器人体验，师生共同参加。'
    packed, messages, diag = pack([record('E1', '科技节报道', text)])
    assert packed['covered_items'] == []
    assert packed['review_items'] == ['活动名称', '活动内容']
    assert packed['allowed_evidence_keys'] == ['E1']
    assert json.loads(messages[1]['content'])['evidence'][0]['excerpt'] == text
    assert answer_pack.pack_unknowns(packed) == []
    assert diag['candidate_evidence_segments'] == 1


def test_relevant_original_precedes_generic_date_when_budget_is_tight(monkeypatch):
    monkeypatch.setattr(evidence_context, '_model_output_limit', lambda *_: 10)
    monkeypatch.setattr(evidence_context, '_token_counter', lambda *_: (
        lambda msgs: 100 + 100 * len(json.loads(msgs[1]['content'])['evidence']), 'test'))
    rows = [record('E1', '毕业生招聘会', '10月8日，学校举办毕业生招聘会，报名时间为10月7日。'),
            record('E2', '科技节报道', '学校举办青少年科技节，开展机器人体验和创新成果展。')]
    packed, messages, diag = pack(rows, items=['举办时间'], config={'tokenizer_model': 'test-model', 'context_tokens': 300})
    assert packed['allowed_evidence_keys'] == ['E2']
    assert packed['items'][0]['status'] == 'needs_review'
    assert diag['omitted_evidence_segments'] == 1
    assert diag['input_tokens'] <= diag['input_limit']


def test_explicit_document_version_mismatch_stays_excluded():
    rows = [record('E1', '审核情况通知（三）', '本次统计数据截至2026年10月20日22:00。')]
    packed, messages, _ = pack(rows, subject='审核情况通知（四）', items=['本次统计截止时间'])
    assert packed['allowed_evidence_keys'] == []
    assert json.loads(messages[1]['content'])['evidence'] == []
    assert packed['items'][0]['status'] == 'missing'
    assert '文件类型或版本' in answer_pack.pack_unknowns(packed)[0]


def test_no_evidence_is_still_missing():
    packed, _, _ = pack([])
    assert not packed['allowed_evidence_keys']
    assert not packed['review_items']
    assert len(answer_pack.pack_unknowns(packed)) == 2


def test_answer_node_does_not_refuse_only_because_hints_are_unmatched(monkeypatch):
    from retrieval import evidence_retrieval
    monkeypatch.setattr(evidence_retrieval, 'configuration', lambda *_: {'tokenizer_model': 'test-model', 'context_tokens': 100000})
    flow = rag_graph.Workflow(Path('synthetic.db'), SimpleNamespace(), SimpleNamespace(model='test-model'))
    state = rag_graph.new_state('学校举办过青少年科技节吗？', [], 'a'*32, 'b'*32, 4_000_000_000,
                                graph_version=cloud_intent.EVIDENCE_GRAPH_VERSION)
    state.update(merged_evidence=[record('E1', '科技节报道', '学校举办青少年科技节，开展机器人体验和创新成果展。')],
                 coverage={'asked': ['活动名称', '活动内容'], 'missing': ['活动名称', '活动内容']},
                 intent={'query_object': '青少年科技节活动', 'query_type': 'discovery'})
    calls = []
    def model(current, key, messages, *_args, **_kwargs):
        calls.append(key)
        assert 'needs_review' in messages[0]['content']
        assert json.loads(messages[1]['content'])['evidence'][0]['key'] == 'E1'
        return AIMessage(content='{"paragraphs":[],"unknowns":[]}')
    flow.model = model
    flow.candidate_answer(state)
    assert calls == ['answer']
    assert 'candidate_raw_answer' not in state or state['candidate_raw_answer'] is None
