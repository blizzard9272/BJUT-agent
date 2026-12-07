import json
from types import SimpleNamespace

from agent import rag_graph


def _state():
    return {
        "query": "测试问题",
        "candidate_raw_answer": {
            "paragraphs": [{"text": "已通过程序校验的段落。", "citations": ["E1"]}],
            "unknowns": [],
        },
        "merged_evidence": [{
            "key": "E1",
            "source_kind": "web",
            "source_identity": "测试来源",
            "locator": "[0,4)",
            "excerpt": "测试原文",
        }],
        "semantic_review_calls": 0,
    }


def _workflow(content):
    workflow = rag_graph.Workflow.__new__(rag_graph.Workflow)
    workflow.model = lambda *args, **kwargs: SimpleNamespace(
        content=content,
        tool_calls=[],
    )
    return workflow


def test_malformed_review_keeps_validated_answer():
    state = _state()
    workflow = _workflow(json.dumps({"needs_revision": False, "items": []}))

    workflow.semantic_review(state)

    assert state["semantic_review_route"] == "success"
    assert state["semantic_review_completed"] is True
    assert state["semantic_review_calls"] == 1
    assert state["semantic_review_summary"]["invalid_review"] == "semantic_review_shape"
    assert state["semantic_review_summary"]["status"] == "not_completed"
    assert state["semantic_review_summary"]["review_passed"] is False
    assert "语义复核未完成" in state["semantic_review_summary"]["message"]
    assert state["candidate_raw_answer"]["paragraphs"]


def test_review_with_unknown_citation_keeps_validated_answer():
    state = _state()
    review = {
        "needs_revision": True,
        "items": [{
            "review_id": "r1",
            "paragraph_index": 0,
            "citation_keys": ["E9"],
            "conclusion": "结论",
            "status": "unsupported",
            "reason": "理由",
        }],
    }
    workflow = _workflow(json.dumps(review))

    workflow.semantic_review(state)

    assert state["semantic_review_route"] == "success"
    assert state["semantic_review_summary"]["invalid_review"] == "semantic_review_shape"
    assert state["candidate_raw_answer"]["paragraphs"][0]["citations"] == ["E1"]
