"""Step-two A: synthetic local-subgraph checks with no real provider calls."""
from pathlib import Path

import pytest

from agent import cloud_intent, local_retrieval_graph
from ingestion.file_import import FileImportService
from ingestion.ingestion import DocumentInput, import_documents
from integrations.embedding_client import EmbeddingError
from integrations.llm_client import ModelError
from persistence.storage import init_db
from retrieval.search import IndexUnavailable, build_index


PDF = (Path(__file__).resolve().parents[1] / "fixtures/pdf/中文分页核验-20240101.pdf").read_bytes()


@pytest.fixture
def simulated_vectors(monkeypatch):
    """Exercise the vector-enabled route without contacting any supplier."""
    calls = []

    def dense(query, target, documents, rows):
        calls.append(query)
        return {}, {"provider": "simulated-cloud", "embedding_status": "ready"}

    monkeypatch.setattr("integrations.local_model.evidence_allowed", lambda *_args: True)
    monkeypatch.setattr("security.cloud_scope.configuration", lambda _target: None)
    monkeypatch.setattr("security.cloud_embedding.configuration", lambda _target: None)
    monkeypatch.setattr("retrieval.hybrid_search.dense_candidates", dense)
    monkeypatch.setattr("persistence.portal_store.get_notice", lambda *_args: None)
    return calls


def task(ident: str, query: str, items: list[str]) -> cloud_intent.RetrievalTask:
    return cloud_intent.RetrievalTask(task_id=ident * 24, round_no=1, branch="local",
                                      query=query, items=items)


def test_indexed_portal_notice_returns_versioned_locatable_body(tmp_path, monkeypatch,
                                                               simulated_vectors):
    target = tmp_path / "portal.sqlite3"
    document = DocumentInput(
        title="合成青岚校内报名通知",
        body="青岚活动报名地点为科学楼A101室。\n\n请携带合成凭证。",
        url="https://my.bjut.edu.cn/notice/synthetic-local-graph",
        published_at="2026-11-01",
    )
    document_id = import_documents([document], target)[0]["id"]
    from agent import section_read
    notice = {
        "document_id": document_id, "title": document.title, "body": document.body,
        "normalized_url": document.url, "department": "合成学院", "category": "院部处通知",
        "first_published_at": None, "latest_published_at": None, "list_published_at": None,
        "first_published_at_raw": None, "latest_published_at_raw": None, "revision": 3,
    }
    notice["content_fingerprint"] = section_read._portal_fingerprint(notice)
    monkeypatch.setattr("persistence.portal_store.get_notice", lambda *_args: dict(notice))
    build_index(target)

    result = local_retrieval_graph.run_local_retrieval(
        task("a", "青岚活动报名地点在哪里？", ["报名地点"]), target)

    assert result.task_id == "a" * 24 and result.status == "hit"
    assert simulated_vectors == ["青岚活动报名地点在哪里？"]
    evidence = result.evidence[0]
    assert evidence.source_kind == "local_document"
    assert evidence.source_identity == f"portal-document:{document_id}"
    assert evidence.version_or_url.startswith("portal-revision:3;fingerprint:")
    assert evidence.locator.startswith("正文字符1—")
    assert "科学楼A101室" in evidence.excerpt
    assert evidence.covered_items == ["报名地点"]


def test_publication_and_pre_registration_dates_do_not_cover_online_registration_time():
    assert not local_retrieval_graph.item_supported(
        "网上报名时间", "网上报名时间另行通知，招生章程已于 9 月 1 日发布。")
    assert not local_retrieval_graph.item_supported(
        "网上报名时间", "预报名时间为9月24日至9月27日。")
    assert local_retrieval_graph.item_supported(
        "预报名时间", "预报名时间为9月24日至9月27日。")
    assert local_retrieval_graph.item_supported(
        "正式报名时间", "正式报名时间为10月5日至10月25日。")
    assert local_retrieval_graph.item_supported(
        "网上报名时间", "已公布的网上报名时间为10月5日至10月25日。")


def test_explicit_online_registration_date_remains_locatable(tmp_path, simulated_vectors):
    target = tmp_path / "registration-date.sqlite3"
    import_documents([DocumentInput(
        title="合成研究生网上报名安排",
        body="网上报名日期为2026年10月5日至10月25日。",
        url="https://my.bjut.edu.cn/notice/synthetic-registration-date",
        published_at="2026-09-01",
    )], target)
    build_index(target)

    result = local_retrieval_graph.run_local_retrieval(task(
        "b", "合成研究生网上报名时间是什么？", ["网上报名时间"]), target)

    assert result.status == "hit" and result.detail_code is None
    evidence = result.evidence[0]
    assert evidence.covered_items == ["网上报名时间"]
    assert "2026年10月5日至10月25日" in evidence.excerpt
    assert evidence.locator.startswith("正文字符1—")


def test_chunk_rrf_degrades_and_reads_same_source_for_multiple_items(tmp_path, monkeypatch, simulated_vectors):
    from retrieval import evidence_retrieval
    target = tmp_path / 'rrf.sqlite3'
    body = ('青岚活动网上报名时间为10月5日至10月25日。\n\n'
            '但往届学生须经学院书面确认。\n\n'
            '青岚活动材料为身份证和学生证。\n\n上一篇：其他活动通知')
    import_documents([DocumentInput(title='合成青岚活动通知', body=body,
        url='https://my.bjut.edu.cn/notice/synthetic-rrf', published_at='2026-09-01')], target)
    build_index(target)
    monkeypatch.setattr(evidence_retrieval, 'configuration', lambda _: {'model_digest': 'a' * 64})
    monkeypatch.setattr(evidence_retrieval, 'index_path', lambda: tmp_path / 'missing.npz')
    query = '青岚活动的网上报名时间和材料是什么？'
    request = task('f', query, ['网上报名时间', '材料']).model_copy(update={
        'reading': cloud_intent.ReadingRequest(original_query=query, summary=False)})
    result = local_retrieval_graph.run_local_retrieval(request, target)
    assert result.status == 'hit'
    assert result.local_diagnostics['mode'] == 'bm25_chunk'
    assert result.local_diagnostics['embedding_error'] == 'dense_index_missing'
    assert result.local_diagnostics['read_documents'] == 1
    assert 0 < result.local_diagnostics['adjacent_characters'] <= 1200
    assert {item for evidence in result.evidence for item in evidence.covered_items} == {'网上报名时间', '材料'}
    for evidence in result.evidence:
        left, right = map(int, evidence.locator.split('字符')[1].split('—'))
        assert body[left - 1:right] == evidence.excerpt
        assert '上一篇' not in evidence.excerpt
        saved = cloud_intent.EvidenceRecord.model_validate_json(evidence.model_dump_json())
        cloud_intent.validate_evidence_version(saved, target)
        with pytest.raises(ValueError, match='local_evidence_range_changed'):
            cloud_intent.validate_evidence_version(saved.model_copy(update={'offsets': [left, right]}), target)


def test_rrf_is_rank_based_deterministic_and_bounded():
    from retrieval.evidence_retrieval import reciprocal_rank
    assert reciprocal_rank([5, 1, 2], [2, 1, 5]) == [
        (2, 1 / 61 + 1 / 63), (5, 1 / 61 + 1 / 63), (1, 2 / 62)]
    assert len(reciprocal_rank(range(100), range(100, 200))) == 50


def test_summary_budget_admits_complete_original_segments():
    import json
    from agent.evidence_context import pack

    excerpts = ['合成资料第一节内容。' * 48, '合成资料第二节内容。' * 48]
    rows = [dict(key=f'E{i}', source_kind='local_document', source_identity='document:1',
                 version_or_url='v1', locator=f'第{i}节', excerpt=excerpt)
            for i, excerpt in enumerate(excerpts, 1)]
    payload = {'question': '概述合成资料', 'asked_items': ['概述'], 'conflicts': []}
    packed, messages, diagnostics = pack('simulated', {'tokenizer_model': 'simulated', 'context_tokens': 7200},
                                         '按原文概述', payload, '', rows, summary=True)
    assert packed['covered_items'] == ['概述']
    assert diagnostics['input_tokens'] <= diagnostics['input_limit']
    admitted = json.loads(messages[1]['content'])['evidence']
    assert [row['excerpt'] for row in admitted] == excerpts[:1]


def test_initial_exam_publication_date_does_not_cover_exam_time():
    assert not local_retrieval_graph.item_supported(
        "初试时间", "9月1日发布初试时间安排。")


def test_explicit_initial_exam_date_remains_locatable(tmp_path, simulated_vectors):
    target = tmp_path / "initial-exam-date.sqlite3"
    import_documents([DocumentInput(
        title="合成研究生初试安排",
        body="初试定于2026年12月20日举行。",
        url="https://my.bjut.edu.cn/notice/synthetic-initial-exam-date",
        published_at="2026-09-01",
    )], target)
    build_index(target)

    result = local_retrieval_graph.run_local_retrieval(
        task("f", "合成研究生初试时间是什么？", ["初试时间"]), target)

    assert result.status == "hit" and result.detail_code is None
    evidence = result.evidence[0]
    assert evidence.covered_items == ["初试时间"]
    assert "2026年12月20日" in evidence.excerpt
    assert evidence.locator.startswith("正文字符1—")


def test_compound_question_keeps_other_evidence_when_exam_has_only_publication_date(
        tmp_path, simulated_vectors):
    target = tmp_path / "exam-compound.sqlite3"
    import_documents([DocumentInput(
        title="合成考试与确认安排",
        body="9月1日发布初试时间安排。\n\n现场确认材料包括身份证和申请表。",
        url="https://my.bjut.edu.cn/notice/synthetic-exam-compound",
        published_at="2026-09-01",
    )], target)
    build_index(target)

    result = local_retrieval_graph.run_local_retrieval(task(
        "0", "合成考试的初试时间和现场确认材料是什么？",
        ["初试时间", "现场确认材料"]), target)

    assert result.status == "hit" and result.detail_code == "local_partial_coverage"
    assert {item for evidence in result.evidence for item in evidence.covered_items} == {"现场确认材料"}


def test_compound_question_keeps_only_direct_item_evidence(tmp_path, simulated_vectors):
    target = tmp_path / "compound.sqlite3"
    import_documents([DocumentInput(
        title="合成研究生网上报名与确认说明",
        body=("合成研究生事项说明。\n\n"
              "网上报名时间另行通知，招生章程已于9月1日发布。\n\n"
              "现场确认材料包括身份证和申请表。"),
        url="https://my.bjut.edu.cn/notice/synthetic-compound",
        published_at="2026-11-02",
    )], target)
    build_index(target)

    result = local_retrieval_graph.run_local_retrieval(task(
        "b", "合成研究生的网上报名时间和现场确认材料是什么？",
        ["网上报名时间", "现场确认材料"]), target)

    assert result.status == "hit" and result.detail_code == "local_partial_coverage"
    assert {item for evidence in result.evidence for item in evidence.covered_items} == {"现场确认材料"}


def test_pdf_evidence_keeps_original_physical_page(tmp_path, simulated_vectors):
    target = tmp_path / "attachment.sqlite3"
    init_db(target)
    files = FileImportService(target)
    preview = files.preview("合成附件页码核验.pdf", PDF)
    saved = files.confirm(preview["preview_id"])
    assert saved["status"] == "saved"

    result = local_retrieval_graph.run_local_retrieval(
        task("c", "请核对合成附件中的海棠", ["海棠"]), target)

    assert result.status == "hit"
    evidence = next(item for item in result.evidence if "海棠" in item.excerpt)
    assert evidence.source_kind == "local_document"
    assert evidence.source_identity == f"document:{saved['document_id']}"
    assert evidence.page_number == 3
    assert "物理第3页" in evidence.locator
    assert evidence.covered_items == ["海棠"]


@pytest.mark.parametrize(
    ("searcher", "status", "detail"),
    [
        (lambda *_args, **_kwargs: {"expanded_reads": {}}, "no_result", "local_no_result"),
        (lambda *_args, **_kwargs: (_ for _ in ()).throw(ModelError("cloud_scope_denied")),
         "restricted", "cloud_scope_denied"),
        (lambda *_args, **_kwargs: (_ for _ in ()).throw(IndexUnavailable("synthetic")),
         "failed", "local_index_unavailable"),
    ],
)
def test_terminal_statuses_are_distinct_and_keep_task_id(tmp_path, searcher, status, detail):
    result = local_retrieval_graph.retrieve_local_task(
        task("d", "合成问题", ["合成事项"]), tmp_path / "unused.sqlite3",
        searcher=searcher, use_vectors=False)
    assert result.task_id == "d" * 24
    assert result.status == status and result.detail_code == detail
    assert result.evidence == []


def test_embedding_failure_degrades_once_to_keyword_search(tmp_path):
    calls = []

    def searcher(_query, _target, *, use_vectors, required_items):
        calls.append((use_vectors, required_items))
        if use_vectors:
            raise EmbeddingError("embedding_unavailable")
        return {"expanded_reads": {}}

    result = local_retrieval_graph.retrieve_local_task(
        task("e", "合成关键词问题", ["合成事项"]), tmp_path / "unused.sqlite3",
        searcher=searcher, use_vectors=True)
    assert calls == [(True, ["合成事项"]), (False, ["合成事项"])]
    assert result.status == "no_result"
    assert result.detail_code == "local_no_result_embedding_degraded"


CAMP_TITLE = "关于举办北京工业大学第七届辅导员素质能力提升训练营的通知"
CAMP_BODY = (
    "各学院：\n\n"
    "为进一步提升辅导员素质能力，学校决定举办第七届辅导员素质能力提升训练营。\n\n"
    "训练营面向全校在岗辅导员，采取专题报告与案例研讨相结合的方式。"
)


def test_related_candidates_survive_when_no_asked_item_is_covered(
        tmp_path, simulated_vectors):
    """Discovery questions must keep a related body instead of dropping it."""
    target = tmp_path / "related-candidate.sqlite3"
    import_documents([DocumentInput(
        title=CAMP_TITLE, body=CAMP_BODY,
        url="https://my.bjut.edu.cn/notice/synthetic-camp",
        published_at="2026-09-01",
    )], target)
    build_index(target)

    result = local_retrieval_graph.run_local_retrieval(task(
        "c", "辅导员素质能力提升训练营近期安排", ["近期辅导员可参加的比赛"]), target)

    assert result.status == "hit"
    assert result.detail_code == "local_related_candidates"
    evidence = result.evidence[0]
    assert evidence.covered_items == []
    assert evidence.related_items == ["近期辅导员可参加的比赛"]
    assert evidence.coverage == [cloud_intent.ItemCoverage(
        item="近期辅导员可参加的比赛", status="related")]
    assert "辅导员素质能力提升训练营" in evidence.excerpt


def test_training_camp_is_never_reported_as_a_competition():
    assert local_retrieval_graph.item_status(
        "辅导员可参加的比赛", CAMP_TITLE + "\n\n" + CAMP_BODY) == "related"
    assert not local_retrieval_graph.item_supported(
        "辅导员可参加的比赛", CAMP_TITLE + "\n\n" + CAMP_BODY)
    assert local_retrieval_graph.item_status(
        "训练营参加对象", "训练营面向全校在岗辅导员。") == "partial"


def test_topic_overlap_alone_never_covers_a_factual_item():
    for item in ("报名时间", "报名资格", "举办地点"):
        assert local_retrieval_graph.item_status(
            item, "训练营报名方式为学院推荐，具体安排另行通知。") != "covered"
        assert not local_retrieval_graph.item_supported(
            item, "训练营报名方式为学院推荐，具体安排另行通知。")


def test_partial_coverage_keeps_related_text_next_to_covered_items(
        tmp_path, simulated_vectors):
    target = tmp_path / "partial-related.sqlite3"
    import_documents([DocumentInput(
        title=CAMP_TITLE, body=CAMP_BODY,
        url="https://my.bjut.edu.cn/notice/synthetic-partial-camp",
        published_at="2026-09-01",
    )], target)
    build_index(target)

    result = local_retrieval_graph.run_local_retrieval(task(
        "b", "合成训练营面向哪些人，什么时候举办？", ["参加对象", "举办时间"]), target)

    assert result.status == "hit"
    assert result.detail_code in {"local_partial_coverage", "local_related_candidates"}
    coverage = {entry.item: entry.status
                for evidence in result.evidence for entry in evidence.coverage}
    assert coverage["参加对象"] != "covered"
    assert set(coverage) == {"参加对象", "举办时间"}
