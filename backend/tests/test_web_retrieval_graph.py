"""Step 2B official-site subgraph tests, with Firecrawl fully simulated."""
from pathlib import Path
import re

import pytest

from agent import rag_agent, web_passage
from agent.cloud_intent import RetrievalTask
from agent.web_retrieval_graph import WebScreeningContext, _public_query, retrieve_web_task
from integrations.llm_client import ModelError
from security import web_scope


URL = "https://yanzhao.bjut.edu.cn/info/1707/17812.htm"
SECOND_URL = "https://yanzhao.bjut.edu.cn/info/1707/17813.htm"
SAVED_EXCERPT = (
    "（一）网上报名\n\n"
    "1.网上报名时间为2025年10月16日—27日，每天9:00—22:00。"
    "网上预报名时间为2025年10月10日—13日，每天9:00—22:00。\n\n"
    "2. 考生应在规定时间内登录“中国研究生招生信息网”（网址：http://yz.chsi.com.cn）"
    "浏览报考须知，并按省级教育招生考试机构、报考点以及报考招生单位的网上公告要求报名。"
    "报名期间，考生可自行修改网上报名信息或重新填报报名信息，但每位考生只能保留一条有效报名信息。"
    "逾期不得修改报名信息。凡不按要求报名、网报信息误填、错填或填报虚假信息而造成不能考试"
    "（含初试和复试）或录取的，后果由考生本人承担。\n\n"
    "（一）初试日期和时间\n\n"
    "2026年全国硕士研究生招生考试初试时间为：2025年12月20日至21日"
    "（每天上午8:30-11:30，下午14:00-17:00）。考试时间以北京时间为准。\n\n"
    "（四）报考我校的考生初试成绩预计可于2026年3月左右通过中国研究生招生信息网"
    "初试成绩查询系统查询。"
)


class FakeBudget:
    path = Path("synthetic.db")

    def __init__(self):
        self.providers = []

    def reserve(self, provider, *args, **kwargs):
        self.providers.append(provider)
        return str(len(self.providers))

    def settle(self, *args, **kwargs):
        return None

    def uncertain(self, *args, **kwargs):
        return None


@pytest.fixture(autouse=True)
def web_policy(monkeypatch):
    config = {"mode": "daily", "version": 2, "enabled": True,
              "domains": ["bjut.edu.cn"], "request": dict(web_scope.REQUEST_DEFAULTS),
              "daily": {"max_searches": 20, "max_reads": 40, "max_credits": 60},
              "day": "2026-11-09", "batch_id": None}
    monkeypatch.setattr(web_scope, "configuration", lambda target=None: config)
    assert web_scope.SESSION.get() is False
    yield
    assert web_scope.SESSION.get() is False


def task(query, *items):
    return RetrievalTask(task_id="a" * 24, round_no=1, branch="web",
                         query=query, items=list(items))


def public_context():
    return WebScreeningContext(confirmed_empty=True)


def search_result():
    return {"success": True, "data": {"web": [
        {"title": "北京工业大学2026年硕士研究生招生章程", "url": URL,
         "description": "报名与考试安排摘要。"},
        {"title": "无关公告", "url": SECOND_URL, "description": "校园活动摘要。"},
    ]}}


def short_page():
    return "北京工业大学2026年硕士研究生招生章程\n\n正式报名时间为2025年10月5日至10月25日。"


def long_page():
    filler = "培养目标与学科建设情况说明。" * 400
    return ("北京工业大学2026年硕士研究生招生章程\n\n一、培养目标\n\n" + filler
            + "\n\n五、初试\n\n初试时间为2025年12月20日至21日。\n\n六、其他事项\n\n请按通知执行。")


def test_public_query_keeps_school_topic_year_and_supplement_changes_missing_item():
    query = "请查询2026年北京工业大学硕士研究生招生章程的报名时间和初试时间，附官方来源。"
    initial = RetrievalTask(task_id="a" * 24, round_no=1, branch="web",
                            query=query, items=["报名时间", "初试时间"])
    supplemental = RetrievalTask(task_id="b" * 24, round_no=2, branch="web",
                                 query=query, items=["初试时间"])
    first = _public_query(initial)
    second = _public_query(supplemental)
    assert all(value in first for value in ("北京工业大学", "2026年", "硕士研究生", "报名时间", "初试时间"))
    assert all(value in second for value in ("北京工业大学", "2026年", "硕士", "章程"))
    assert "报名时间" not in second and first != second
    homepage = _public_query(task("请查询北京工业大学官网并说明学校主页标题，附官方来源。", "学校主页标题"))
    assert "北京工业大学" in homepage and "学校主页标题" in homepage and "请查询" not in homepage


def test_simulated_supplement_sends_a_different_missing_item_query(monkeypatch):
    searches = []

    def firecrawl(budget, kind, payload, credits):
        assert kind == "search"
        searches.append(payload["query"])
        return {"success": True, "data": {"web": []}}, 0

    monkeypatch.setattr(rag_agent, "_firecrawl", firecrawl)
    query = "2026年北工大硕士研究生报名时间和初试时间是什么？"
    first = RetrievalTask(task_id="a" * 24, round_no=1, branch="web",
                          query=query, items=["报名时间", "初试时间"])
    second = RetrievalTask(task_id="b" * 24, round_no=2, branch="web",
                           query=query, items=["初试时间"])
    first_result = retrieve_web_task(first, Path("synthetic.db"), FakeBudget(),
                                     screening_context=public_context())
    second_result = retrieve_web_task(second, Path("synthetic.db"), FakeBudget(),
                                      screening_context=public_context())
    assert first_result.detail_code == second_result.detail_code == "web_provider_no_result"
    assert searches[0] != searches[1]
    assert "报名时间" in searches[0] and "报名时间" not in searches[1]
    assert first_result.search_diagnostics.query_variant == "initial"
    assert second_result.search_diagnostics.query_variant == "supplemental"
    assert first_result.search_diagnostics.query_fingerprint != second_result.search_diagnostics.query_fingerprint


@pytest.mark.parametrize(("response", "status", "detail", "reason", "field"), [
    ({"success": True, "data": {"web": []}}, "no_result", "web_provider_no_result",
     "provider_no_result", "provider_count"),
    ({"success": True, "data": {"web": {}}}, "failed", "web_search_response_invalid",
     "response_parse_failed", "invalid_item_count"),
    ({"success": True, "data": {"web": [
        {"title": "站外结果", "url": "https://example.com/page", "description": "摘要"}]}},
     "no_result", "web_domain_filtered", "domain_filtered", "domain_filtered_count"),
    ({"success": True, "data": {"web": [
        {"title": "北京工业大学2025年硕士研究生招生章程", "url": URL,
         "description": "摘要"}]}},
     "no_result", "web_year_filtered", "year_filtered", "year_filtered_count"),
])
def test_search_diagnostics_distinguish_empty_parse_domain_and_year(
        monkeypatch, response, status, detail, reason, field):
    monkeypatch.setattr(rag_agent, "_firecrawl", lambda *args: (response, 0))
    result = retrieve_web_task(task("2026年北工大硕士研究生招生章程", "招生章程"),
                               Path("synthetic.db"), FakeBudget(),
                               screening_context=public_context())
    assert result.status == status and result.detail_code == detail
    diagnostics = result.search_diagnostics
    assert diagnostics.failure_reason == reason
    if field == "provider_count":
        assert diagnostics.provider_count == 0
    elif field == "invalid_item_count":
        assert diagnostics.parsed_count == 0
    else:
        assert getattr(diagnostics, field) == 1
    assert diagnostics.accepted_count == 0


def test_question_without_url_searches_then_reads_official_body(monkeypatch):
    calls = []

    def firecrawl(budget, kind, payload, credits):
        calls.append((kind, payload))
        if kind == "search":
            return search_result(), 2
        assert web_scope.SESSION.get() is True
        return ({"success": True, "data": {"markdown": short_page(),
                 "metadata": {"title": "北京工业大学2026年硕士研究生招生章程",
                              "sourceURL": payload["url"], "statusCode": 200}}}, 1)

    monkeypatch.setattr(rag_agent, "_firecrawl", firecrawl)
    budget = FakeBudget()
    private = "本机资料片段甲乙丙丁戊己庚辛壬癸，不得发送给搜索供应商。"
    result = retrieve_web_task(task("2026年北工大硕士研究生报名时间是什么？", "报名时间"),
                               Path("synthetic.db"), budget,
                               screening_context=WebScreeningContext(private_fragments=[private]))
    assert [kind for kind, _ in calls] == ["search", "read"]
    assert all(private not in str(payload) for _, payload in calls)
    assert result.status == "hit" and result.task_id == "a" * 24
    assert result.evidence[0].version_or_url == URL
    assert "正式报名时间" in result.evidence[0].excerpt
    assert result.evidence[0].covered_items == ["报名时间"]
    assert result.search_diagnostics.provider_count == 2
    assert result.search_diagnostics.parsed_count == 2
    assert result.search_diagnostics.accepted_count == 2
    assert result.search_diagnostics.failure_reason is None
    assert budget.providers == []  # the simulated transport replaces provider/ledger I/O


def test_supplied_official_url_is_read_without_search(monkeypatch):
    calls = []

    def firecrawl(budget, kind, payload, credits):
        calls.append(kind)
        assert kind == "read" and payload["url"] == URL
        return ({"success": True, "data": {"markdown": short_page(),
                 "metadata": {"title": "指定官网通知", "sourceURL": URL,
                              "statusCode": 200}}}, 1)

    monkeypatch.setattr(rag_agent, "_firecrawl", firecrawl)
    result = retrieve_web_task(task(f"请核对 {URL} 的报名时间", "报名时间"),
                               Path("synthetic.db"), FakeBudget())
    assert calls == ["read"]
    assert result.status == "hit" and len(result.evidence) == 1


@pytest.mark.parametrize("context", [
    WebScreeningContext(prior_user_messages=["内部评审安排甲乙丙丁戊己庚辛壬癸，仅供本地处理。"]),
    WebScreeningContext(private_fragments=["内部评审安排甲乙丙丁戊己庚辛壬癸，仅供本地处理。"]),
])
def test_repeated_history_or_private_fragment_never_calls_firecrawl(monkeypatch, context):
    calls = []
    monkeypatch.setattr(rag_agent, "_firecrawl",
                        lambda *args, **kwargs: calls.append(args) or ({}, 0))
    monkeypatch.setattr(web_scope, "session",
                        lambda *args, **kwargs: pytest.fail("blocked query opened web session"))
    # The existing bounded rewrite can select the public document phrase and
    # omit the private tail; the original question must still be screened.
    query = ("请查找2026年北工大硕士研究生招生章程；"
             "内部评审安排甲乙丙丁戊己庚辛壬癸，仅供本地处理。")
    result = retrieve_web_task(task(query, "评审安排"), Path("synthetic.db"), FakeBudget(),
                               screening_context=context)
    assert result.status == "restricted"
    assert result.detail_code == "web_query_blocked"
    assert calls == []


def test_missing_screening_context_refuses_search_before_firecrawl(monkeypatch):
    calls = []
    monkeypatch.setattr(rag_agent, "_firecrawl",
                        lambda *args, **kwargs: calls.append(args) or ({}, 0))
    monkeypatch.setattr(web_scope, "session",
                        lambda *args, **kwargs: pytest.fail("missing context opened web session"))
    result = retrieve_web_task(task("2026年北工大硕士研究生报名时间是什么？", "报名时间"),
                               Path("synthetic.db"))
    assert result.status == "restricted"
    assert result.detail_code == "web_screening_context_required"
    assert calls == []


def test_history_identical_to_current_query_is_still_private(monkeypatch):
    calls = []
    query = "合成私有安排甲乙丙丁戊己庚辛壬癸，只允许在本机核对。"
    context = WebScreeningContext(prior_user_messages=[query])
    monkeypatch.setattr(rag_agent, "_firecrawl",
                        lambda *args, **kwargs: calls.append(args) or ({}, 0))
    monkeypatch.setattr(web_scope, "session",
                        lambda *args, **kwargs: pytest.fail("identical history opened web session"))
    result = retrieve_web_task(task(query, "私有安排"), Path("synthetic.db"), FakeBudget(),
                               screening_context=context)
    assert result.status == "restricted"
    assert result.detail_code == "web_query_blocked"
    assert calls == []


def test_partial_coverage_keeps_body_and_marks_unverified_item(monkeypatch):
    def firecrawl(budget, kind, payload, credits):
        assert kind == "read"
        return ({"success": True, "data": {"markdown": short_page(),
                 "metadata": {"title": "指定官网通知", "sourceURL": URL,
                              "statusCode": 200}}}, 1)

    monkeypatch.setattr(rag_agent, "_firecrawl", firecrawl)
    result = retrieve_web_task(
        task(f"请核对 {URL} 的报名时间和初试时间", "报名时间", "初试时间"),
        Path("synthetic.db"), FakeBudget())
    assert result.status == "hit" and len(result.evidence) == 1
    assert result.evidence[0].covered_items == ["报名时间"]
    assert result.detail_code == "partial_coverage:unverified=初试时间"


def test_long_page_keeps_late_answer_and_verifiable_locator(monkeypatch):
    body = long_page()
    assert body.index("初试时间") > 4000

    def firecrawl(budget, kind, payload, credits):
        if kind == "search":
            return search_result(), 2
        return ({"success": True, "data": {"markdown": body,
                 "metadata": {"title": "北京工业大学2026年硕士研究生招生章程",
                              "sourceURL": URL, "statusCode": 200}}}, 1)

    monkeypatch.setattr(rag_agent, "_firecrawl", firecrawl)
    result = retrieve_web_task(task("2026年北工大硕士研究生初试时间是什么？", "初试时间"),
                               Path("synthetic.db"), FakeBudget(),
                               screening_context=public_context())
    evidence = result.evidence[0]
    assert result.status == "hit" and "12月20日至21日" in evidence.excerpt
    assert "规范化网页正文字符" in evidence.locator
    starts = [int(value) for value in re.findall(r'\[(\d+),', evidence.locator)]
    assert max(starts) > 4000
    assert evidence.fingerprint and len(evidence.fingerprint) == 64


@pytest.mark.parametrize("mode, expected", [("summary_only", "no_result"),
                                              ("quota", "restricted")])
def test_summary_or_exhausted_quota_never_becomes_body_evidence(monkeypatch, mode, expected):
    def firecrawl(budget, kind, payload, credits):
        if mode == "quota":
            raise ModelError("web_budget_exhausted")
        if kind == "search":
            return search_result(), 2
        return ({"success": True, "data": {
                 "metadata": {"title": "只有摘要的结果", "sourceURL": URL,
                              "statusCode": 200}}}, 1)

    monkeypatch.setattr(rag_agent, "_firecrawl", firecrawl)
    result = retrieve_web_task(task("2026年北工大硕士研究生报名时间是什么？", "报名时间"),
                               Path("synthetic.db"), FakeBudget(),
                               screening_context=public_context())
    assert result.status == expected
    assert result.evidence == []


def test_provider_failure_has_failed_status_and_no_evidence(monkeypatch):
    monkeypatch.setattr(rag_agent, "_firecrawl",
                        lambda *args, **kwargs: (_ for _ in ()).throw(
                            ModelError("firecrawl_unavailable")))
    result = retrieve_web_task(task("2026年北工大硕士研究生报名时间是什么？", "报名时间"),
                               Path("synthetic.db"), FakeBudget(),
                               screening_context=public_context())
    assert result.status == "failed"
    assert result.detail_code == "firecrawl_unavailable"
    assert result.evidence == []


@pytest.mark.parametrize("body, item, expected, supported_text", [
    ("网上报名时间另行通知，招生章程已于9月1日发布。",
     "网上报名时间", "no_result", None),
    ("9月1日发布网上报名时间安排。",
     "网上报名时间", "no_result", None),
    ("9月1日发布初试时间安排。",
     "初试时间", "no_result", None),
    ("网上报名时间为10月16日至27日。",
     "网上报名时间", "hit", "10月16日至27日"),
    ("初试定于12月20日。",
     "初试时间", "hit", "初试定于12月20日"),
])
def test_date_must_be_explicitly_linked_to_asked_item(
        monkeypatch, body, item, expected, supported_text):
    calls = []

    def firecrawl(budget, kind, payload, credits):
        calls.append(kind)
        assert kind == "read"
        return ({"success": True, "data": {"markdown": body,
                 "metadata": {"title": "指定官网通知", "sourceURL": URL,
                              "statusCode": 200}}}, 1)

    monkeypatch.setattr(rag_agent, "_firecrawl", firecrawl)
    result = retrieve_web_task(task(f"请核对 {URL} 的{item}", item),
                               Path("synthetic.db"), FakeBudget())
    assert calls == ["read"]
    assert result.status == expected
    if expected == "hit":
        evidence = result.evidence[0]
        assert evidence.covered_items == [item]
        assert supported_text in evidence.excerpt
        spans = [[int(start), int(end)] for start, end in
                 re.findall(r'\[(\d+),(\d+)\)', evidence.locator)]
        assert web_passage.verify(body, evidence.excerpt, spans)
    else:
        assert result.evidence == []


def _retrieve_saved_body(monkeypatch, body, item):
    calls = []

    def firecrawl(budget, kind, payload, credits):
        calls.append(kind)
        assert kind == "read"
        return ({"success": True, "data": {"markdown": body,
                 "metadata": {"title": "指定官网通知", "sourceURL": URL,
                              "statusCode": 200}}}, 1)

    monkeypatch.setattr(rag_agent, "_firecrawl", firecrawl)
    result = retrieve_web_task(
        task(f"请核对 {URL} 的北京工业大学2026年硕士研究生网上报名截止到哪天？", item),
        Path("synthetic.db"), FakeBudget())
    return calls, result


DEADLINE_ITEM = "北京工业大学2026年硕士研究生网上报名截止日期"


def test_saved_excerpt_covers_registration_deadline(monkeypatch):
    calls, result = _retrieve_saved_body(monkeypatch, SAVED_EXCERPT, DEADLINE_ITEM)
    assert calls == ["read"]
    assert result.status == "hit"
    evidence = result.evidence[0]
    assert evidence.covered_items == [DEADLINE_ITEM]
    assert "10月16日" in evidence.excerpt
    assert "27日" in evidence.excerpt


def test_pre_registration_date_does_not_cover_deadline(monkeypatch):
    body = ("（一）网上报名\n\n"
            "1.网上预报名时间为2025年10月10日—13日，每天9:00—22:00。")
    calls, result = _retrieve_saved_body(monkeypatch, body, DEADLINE_ITEM)
    assert calls == ["read"]
    assert result.status == "no_result"
    assert result.evidence == []


def test_publication_date_does_not_cover_registration_deadline(monkeypatch):
    body = ("（一）网上报名\n\n"
            "本章程发布日期为2025年9月1日。")
    calls, result = _retrieve_saved_body(monkeypatch, body, DEADLINE_ITEM)
    assert calls == ["read"]
    assert result.status == "no_result"
    assert result.evidence == []


MIXED_FEE_ITEM = "青竹公开体验活动的材料费"
MIXED_QUERY = ("青竹公开体验活动的材料费是多少？另外，"
               "北京工业大学2026年硕士研究生网上报名截止到哪天？")
MIXED_PAGE = (
    "北京工业大学2026年硕士研究生招生章程\n\n"
    "（一）网上报名\n\n"
    "1.网上报名时间为2025年10月16日—27日，每天9:00—22:00。"
    "网上预报名时间为2025年10月10日—13日，每天9:00—22:00。\n"
)


def mixed_task(round_no=1, items=None):
    return RetrievalTask(task_id="c" * 24, round_no=round_no, branch="web",
                         query=MIXED_QUERY, items=list(items or [MIXED_FEE_ITEM, DEADLINE_ITEM]))


def test_mixed_question_sends_only_the_verifiable_item_to_the_provider():
    from agent.web_retrieval_graph import _focus_items
    assert _focus_items(mixed_task()) == [DEADLINE_ITEM]
    query = _public_query(mixed_task())
    assert "北京工业大学" in query and "2026年" in query
    assert "网上报名截止日期" in query
    assert "青竹" not in query and "材料费" not in query


def test_text_only_question_still_requires_every_item():
    from agent.web_retrieval_graph import _focus_items
    assert _focus_items(task("学校有哪些办事指南？", "办事指南", "办理地点")) == [
        "办事指南", "办理地点"]


def test_mixed_question_stops_reading_once_dated_item_is_covered(monkeypatch):
    calls = []

    def firecrawl(budget, kind, payload, credits):
        calls.append((kind, payload))
        if kind == "search":
            return ({"success": True, "data": {"web": [
                {"title": "北京工业大学2026年硕士研究生招生章程", "url": URL,
                 "description": "网上报名时间与初试安排。"},
                {"title": "校园活动公告", "url": SECOND_URL, "description": "活动摘要。"},
            ]}}, 2)
        assert payload["url"] == URL
        return ({"success": True, "data": {"markdown": MIXED_PAGE,
                 "metadata": {"title": "北京工业大学2026年硕士研究生招生章程",
                              "sourceURL": URL, "statusCode": 200}}}, 1)

    monkeypatch.setattr(rag_agent, "_firecrawl", firecrawl)
    result = retrieve_web_task(mixed_task(), Path("synthetic.db"), FakeBudget(),
                               screening_context=public_context())
    assert [kind for kind, _ in calls] == ["search", "read"]
    phrase = str(calls[0][1]["query"])
    assert "青竹" not in phrase and "网上报名" in phrase
    assert result.status == "hit"
    assert result.evidence[0].covered_items == [DEADLINE_ITEM]
    assert result.detail_code == f"partial_coverage:unverified={MIXED_FEE_ITEM}"


def test_explicit_target_retries_empty_first_search_with_focused_query(monkeypatch):
    searches = []

    def firecrawl(budget, kind, payload, credits):
        if kind == "search":
            searches.append(payload["query"])
            if len(searches) == 1:
                return {"success": True, "data": {"web": []}}, 0
            return search_result(), 2
        return ({"success": True, "data": {"markdown": short_page(),
                 "metadata": {"title": "北京工业大学2026年硕士研究生招生章程",
                              "sourceURL": payload["url"], "statusCode": 200}}}, 1)

    monkeypatch.setattr(rag_agent, "_firecrawl", firecrawl)
    result = retrieve_web_task(
        task("2026年北京工业大学硕士研究生招生章程中报名时间是什么？", "报名时间"),
        Path("synthetic.db"), FakeBudget(), screening_context=public_context())
    assert result.status == "hit"
    assert len(searches) == 2
    assert "章程" in searches[1]
    assert "请查询" not in searches[1]
    assert result.search_diagnostics.query_variant == "initial"


def test_named_ordinal_keeps_reads_for_supplemental_round(monkeypatch):
    calls = []

    def firecrawl(budget, kind, payload, credits):
        calls.append(kind)
        if kind == "search":
            return ({"success": True, "data": {"web": [
                {"title": "校园活动公告", "url": URL, "description": "活动摘要。"},
                {"title": "学院新闻", "url": SECOND_URL, "description": "新闻摘要。"},
            ]}}, 2)
        return ({"success": True, "data": {"markdown": "学院新闻正文，与审核名单无关。" * 20,
                 "metadata": {"title": "学院新闻", "sourceURL": payload["url"],
                              "statusCode": 200}}}, 1)

    monkeypatch.setattr(rag_agent, "_firecrawl", firecrawl)
    result = retrieve_web_task(
        task("2027年审核通知（四）中网上报名截止时间是什么？", "网上报名截止时间"),
        Path("synthetic.db"), FakeBudget(), screening_context=public_context())
    assert calls.count("read") == 1
    assert result.status in {"no_result", "failed"}
    assert result.detail_code != "rag_turn_limit"
