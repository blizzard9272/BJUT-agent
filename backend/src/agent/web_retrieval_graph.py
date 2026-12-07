"""Independent public-web retrieval subgraph for ``RetrievalTask(branch='web')``.

The parent graph decides whether a web task should exist.  This module only
executes an already-dispatched task: an allowed URL in the task is read
directly; otherwise the public query is screened, searched, and the most
relevant returned official pages are read.  Search snippets are never evidence.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from agent import document_target, rag_agent, web_passage
from agent.cloud_intent import BranchResult, EvidenceRecord, RetrievalTask, SearchDiagnostics
from integrations.llm_client import ModelError
from persistence.rag_budget import BudgetError, RagBudget
from security import web_scope


_RESTRICTED = {
    "official_url_required",
    "rag_budget_exhausted",
    "rag_turn_limit",
    "web_budget_exhausted",
    "web_disabled",
    "web_query_blocked",
    "web_screening_context_required",
    "web_scope_denied",
}
_URL = re.compile(r'https?://[^\s<>"\']+')
_MISSING_SCREENING_CONTEXT = object()


class WebScreeningContext(BaseModel):
    """Server-prepared, local-only material used to screen outbound queries.

    Prior user messages follow the existing conservative rule and are treated as
    private comparison text. ``private_fragments`` carries already-known local
    excerpts available before parallel retrieval starts.  An empty context must
    be an explicit server assertion instead of an omitted argument.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    prior_user_messages: list[str] = Field(default_factory=list, max_length=16)
    private_fragments: list[str] = Field(default_factory=list, max_length=24)
    confirmed_empty: bool = False

    @model_validator(mode="after")
    def validate_confirmation(self):
        has_material = any(value.strip() for value in
                           [*self.prior_user_messages, *self.private_fragments])
        if self.confirmed_empty and has_material:
            raise ValueError("confirmed empty context contains material")
        if not self.confirmed_empty and not has_material:
            raise ValueError("empty context must be explicitly confirmed")
        return self


class WebRetrievalState(TypedDict, total=False):
    """Private state; only ``result`` crosses the subgraph boundary."""

    task: dict
    screening_context: dict | None
    screening_context_present: bool
    tool_state: dict
    candidates: list[dict]
    search_completed: bool
    attempted_reads: int
    provider_failure: str | None
    terminal_status: str | None
    detail_code: str | None
    search_diagnostics: dict | None
    result: dict


def _urls(query: str) -> tuple[list[str], list[str]]:
    supplied = [match.rstrip('.,;，。；:!?！？)]}】》') for match in _URL.findall(query)]
    allowed = list(dict.fromkeys(url for url in supplied if rag_agent._official_url(url)))
    return supplied, allowed


def _screening_preflight(task: RetrievalTask, screening_context):
    """Validate search-only context before a branch or network session starts."""
    supplied, allowed = _urls(task.query)
    if supplied and not allowed:
        return None, BranchResult(task_id=task.task_id, status="restricted", evidence=[],
                                  detail_code="official_url_required")
    if allowed:
        return None, None
    if screening_context is _MISSING_SCREENING_CONTEXT:
        return None, BranchResult(task_id=task.task_id, status="restricted", evidence=[],
                                  detail_code="web_screening_context_required")
    try:
        context = WebScreeningContext.model_validate(screening_context)
    except ValidationError:
        return None, BranchResult(task_id=task.task_id, status="failed", evidence=[],
                                  detail_code="web_screening_context_invalid")
    outbound_query = _public_query(task)
    tool_state = _tool_state(task, outbound_query=outbound_query, allowed_urls=[],
                             screening_context=context)
    if not rag_agent._web_query_allowed(tool_state, outbound_query):
        return None, BranchResult(task_id=task.task_id, status="restricted", evidence=[],
                                  detail_code="web_query_blocked")
    return context, None


def _item_specs(task: RetrievalTask) -> list[dict]:
    """Translate frozen item labels into the selector's per-item shape."""
    recognised = web_passage.items_for(task.query)
    specs = []
    for key in task.items:
        match = next((item for item in recognised
                      if item["key"] == key or item["key"] in key or key in item["key"]), None)
        if match is None:
            match = next((item for item in recognised
                          if item["key"] != "问题"
                          and any(word in key for word in item["words"])), None)
        if match:
            words = tuple(dict.fromkeys((key, *match["words"])))
            kind = match["kind"]
        else:
            compact = re.sub(r'\s+', '', key)
            stem = re.sub(r'(?:具体)?(?:时间|日期|时段|条件|要求|材料|流程|方式)$', '', compact)
            words = tuple(dict.fromkeys(word for word in (compact, stem) if len(word) >= 2))
            kind = "date" if re.search(r'时间|日期|时段|截止|哪天|何时|几点', compact) else "text"
        specs.append({"key": key, "words": words or (key,), "kind": kind})
    return specs


def _focus_items(task: RetrievalTask) -> list[str]:
    """Return the items that actually bound this branch's read budget.

    A mixed question hands the web branch every asked item, including topics
    only the local library can answer.  Requiring those would keep the read
    loop running until the whole shared budget is spent on pages that can
    never mention them, and the dated item -- the one an official page can
    verify -- would be reported as covered by luck or not at all.  When the
    task carries a dated item the branch stops as soon as that item is
    covered; otherwise every item still has to be covered.
    """
    specs = _item_specs(task)
    dated = [spec["key"] for spec in specs if spec["kind"] == "date"]
    return dated or [spec["key"] for spec in specs]


_SUBJECT_TERMS = (
    "硕士研究生", "博士研究生", "研究生", "本科招生", "本科生", "留学生",
    "国际学生", "推免", "保研", "奖学金", "竞赛", "图书馆", "校园卡",
    "招生章程", "招生简章", "招生专业目录", "报考指南", "学校主页", "主页",
)


def _clean_public_topic(value: str) -> str:
    text = _URL.sub(" ", str(value or ""))
    text = re.sub(r"北京工业大学|北工大", " ", text)
    text = re.sub(r"20\d{2}年?", " ", text)
    for phrase in (
        "附上官方来源", "附官方来源", "官方来源", "官方网站", "官网",
        "请查询", "请查找", "请搜索", "请核对", "帮我查询", "帮我查找",
        "请问", "查询", "查找", "搜索", "核对", "说明", "告诉我",
        "是什么", "有哪些", "什么时候", "如何", "怎么", "是否",
    ):
        text = text.replace(phrase, " ")
    text = re.sub(r"(?:^|\s)并(?:\s|$)", " ", text)
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", " ", text).strip()


def _supplement_hints(items: list[str]) -> list[str]:
    text = " ".join(items)
    hints = []
    if re.search(r"标题|主页|首页", text):
        hints.extend(("首页", "标题"))
    if re.search(r"时间|日期|截止|何时", text):
        hints.extend(("官方通知", "日期"))
    if re.search(r"条件|要求|资格|对象", text):
        hints.extend(("官方办法", "条件"))
    if re.search(r"材料|流程|方式|申请", text):
        hints.extend(("办事指南", "材料"))
    return hints or ["官方通知"]


def _public_query(task: RetrievalTask) -> str:
    """Build a bounded public query without leaking local body text.

    The first search keeps the school, year and cleaned natural-language topic.
    A supplemental task uses only the stable subject plus its missing items and
    deterministic hints, so the second provider call cannot repeat the first.
    """
    years = list(dict.fromkeys(re.findall(r"20\d{2}年?", task.query)))
    subjects = []
    for term in _SUBJECT_TERMS:
        if term in task.query and not any(term in existing for existing in subjects):
            subjects.append(term)
    items = [_clean_public_topic(item) for item in task.items]
    items = [item for item in items if item]
    specs = _item_specs(task)
    dated = [_clean_public_topic(spec["key"]) for spec in specs if spec["kind"] == "date"]
    dated = [item for item in dated if item]
    target = document_target.constraints(task.query)
    target_terms = list(target.get("query_terms") or [])
    mixed = bool(dated) and any(spec["kind"] != "date" for spec in specs)
    if task.round_no == 1:
        if mixed:
            # A mixed question carries a local-only topic in the same sentence.
            # Sending that sentence would pull the provider towards pages that
            # cannot hold the dated fact, so only the verifiable items are sent.
            terms = ["北京工业大学", *years, *target_terms, *subjects, *dated]
        else:
            terms = ["北京工业大学", *years, *target_terms,
                     _clean_public_topic(task.query), *items]
    elif target.get("doc_type"):
        # A supplemental search for a named document must not repeat the long
        # natural-language sentence that failed the first time.  Keep only the
        # stable object (school/year/degree/type/ordinal) plus topic words.
        terms = document_target.focused_terms(task.query)
    else:
        terms = ["北京工业大学", *years, *target_terms, *subjects, *items,
                 *_supplement_hints(items)]
    unique = []
    for term in terms:
        normalized = re.sub(r"\s+", " ", str(term or "")).strip()
        if normalized and normalized not in unique:
            unique.append(normalized)
    result = " ".join(unique)[:web_scope.MAX_QUERY]
    if task.round_no > 1:
        initial = _public_query(task.model_copy(update={"round_no": 1}))
        if result == initial:
            result = (result + " 相关页面")[:web_scope.MAX_QUERY]
    return result


def _search_diagnostics(task: RetrievalTask, tool_state: dict, output: dict) -> SearchDiagnostics:
    raw = dict(output.get("search_diagnostics") or {})
    query = str(tool_state.get("outbound_query") or "")
    raw.update(
        query_variant="initial" if task.round_no == 1 else "supplemental",
        query_fingerprint=sha256(query.encode()).hexdigest(),
    )
    return SearchDiagnostics.model_validate(raw)


def _tool_state(task: RetrievalTask, *, outbound_query: str, allowed_urls: list[str],
                screening_context: WebScreeningContext | None) -> dict:
    years = {int(value) for value in re.findall(r'20\d{2}', task.query)}
    messages = [{"role": "system", "content": "local outbound screening context"}]
    local = {}
    if screening_context:
        messages.extend({"role": "user", "content": value}
                        for value in screening_context.prior_user_messages if value.strip())
        # Explicitly supplied history is also represented as local private
        # comparison material.  This preserves every history row even when the
        # legacy message adapter skips a row identical to state.query.
        private_values = [*screening_context.prior_user_messages,
                          *screening_context.private_fragments]
        for index, value in enumerate(private_values, 1):
            if value.strip():
                local[f"screening:{index}"] = (f"S{index}", {
                    "source_kind": "file", "excerpt": value, "url": None})
    return {
        "request_id": task.task_id,
        # Keep the original question here: rag_agent._web_query_allowed checks
        # both state.query and the actual candidate sent to Firecrawl.
        "query": task.query,
        "original_query": task.query,
        "outbound_query": outbound_query,
        "messages": messages,
        "local": local,
        "external": {},
        "expanded_reads": {},
        "url_map": {},
        "read_cache": {},
        "searched_local_queries": [],
        "latest_local_year": None,
        "force_finalize": False,
        "web_notice": None,
        "explicit_web": True,
        "query_urls": allowed_urls,
        "provided_urls": allowed_urls,
        "requested_year": next(iter(years)) if len(years) == 1 else None,
        "searches": 0,
        "reads": 0,
        "web_trace": {"queries": [], "pages": []},
        "web_items": _item_specs(task),
    }


def _candidate_score(item: dict, task: RetrievalTask, index: int) -> tuple[int, int]:
    haystack = web_passage.squeeze(" ".join(
        str(item.get(key) or "") for key in ("title", "snippet", "url")))
    score = 0
    target = document_target.constraints(task.query)
    status, _ = document_target.candidate_status(
        str(item.get("title") or ""), str(item.get("url") or ""), target)
    # An explicit object outranks incidental keyword overlap.  A clear
    # contradiction is demoted but still kept in the list; missing metadata
    # (unknown) is neutral and may still be read when nothing better exists.
    score += {"match": 100, "unknown": 0, "mismatch": -100}.get(status, 0)
    for year in re.findall(r'20\d{2}', task.query):
        score += 20 if year in haystack else 0
    for asked in task.items:
        compact = web_passage.squeeze(asked)
        stem = re.sub(r'(?:时间|日期|时段|条件|要求|材料|流程|方式)$', '', compact)
        score += 8 if compact and compact in haystack else 0
        score += 3 if len(stem) >= 2 and stem in haystack else 0
        # Abstract labels rarely appear verbatim in a page title or snippet;
        # their content terms still distinguish the right page from unrelated
        # official news without changing the accepted set.
        score += min(6, 2 * sum(1 for term in web_passage.content_terms(asked)
                                if term in haystack))
    for topic in ("招生章程", "招生简章", "通知", "公告", "办法", "指南"):
        if topic in task.query and topic in haystack:
            score += 5
    for spec in _item_specs(task):
        if spec["kind"] != "date":
            continue
        for word in spec["words"]:
            if len(word) >= 2 and word in haystack:
                score += 2
    return score, -index


def _rank_candidates(items: list[dict], task: RetrievalTask) -> list[dict]:
    indexed = list(enumerate(item for item in items if isinstance(item, dict) and item.get("url")))
    indexed.sort(key=lambda pair: _candidate_score(pair[1], task, pair[0]), reverse=True)
    return [item for _, item in indexed]


def _apply_update(state: dict, update: dict) -> dict:
    merged = dict(state)
    merged.update({key: value for key, value in update.items() if key != "output"})
    return merged


def _detail(prefix: str, items: list[str] | None = None) -> str:
    suffix = ",".join(items) if items else ""
    return (prefix + suffix)[:120]


def _locator(spans: list) -> str:
    ranges = [f"[{start},{end})" for start, end in spans]
    return ("规范化网页正文字符" + "、".join(ranges))[:500]


def _source_target(source: dict, target: dict) -> tuple[str, list[str]]:
    return document_target.candidate_status(
        str(source.get("title") or ""), str(source.get("url") or ""), target)


def _log_selection(task: RetrievalTask, candidate: dict, status: str,
                   reasons: list[str], read: bool, covered: list[str]) -> None:
    path = os.environ.get("BJUT_WEB_SELECTION_LOG")
    if not path:
        return
    row = {
        "task_id": task.task_id,
        "round": task.round_no,
        "query": task.query[:300],
        "title": str(candidate.get("title") or "")[:300],
        "url": str(candidate.get("url") or "")[:500],
        "target_status": status,
        "reasons": reasons,
        "read": read,
        "covered_items": covered,
    }
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _evidence(tool_state: dict) -> tuple[list[EvidenceRecord], list[str]]:
    records = []
    covered = set()
    target = document_target.constraints(
        tool_state.get("original_query") or tool_state.get("query") or "")
    for _, source in (tool_state.get("external") or {}).values():
        status, _ = _source_target(source, target)
        if status == "mismatch":
            # A page with an explicit wrong year/type/ordinal/degree must not
            # become evidence for a question that named another object.
            continue
        text = source.get("_text") or ""
        # The existing reader keeps up to 6000 characters for answer generation,
        # while the frozen branch contract permits 4000.  Re-run the same
        # selector at the contract boundary instead of truncating a verified
        # passage (which could remove a late covered fact while retaining its
        # coverage flag).
        passage = web_passage.select(
            text,
            tool_state.get("original_query") or tool_state.get("query") or "",
            limit=4000,
            items=tool_state.get("web_items") or None,
        )
        items = [item.get("key") for item in passage.get("items") or []
                 if item.get("covered") and item.get("key")]
        if not items:
            continue
        excerpt = passage.get("text") or ""
        spans = passage.get("spans") or []
        if not web_passage.verify(text, excerpt, spans):
            raise ModelError("sources_changed")
        records.append(EvidenceRecord(
            source_kind="public_web",
            source_identity=str(source.get("title") or source.get("url"))[:300],
            version_or_url=str(source["url"]),
            locator=_locator(spans),
            excerpt=excerpt,
            covered_items=items[:8],
            fingerprint=source.get("_sha256"),
        ))
        covered.update(items)
    return records, sorted(covered)


class WebRetrievalSubgraph:
    """Compiled, independently invokable official-site retrieval branch."""

    def __init__(self, target, budget):
        self.target = Path(target).resolve()
        self.budget = budget
        self.graph = self._build()

    def _build(self):
        builder = StateGraph(WebRetrievalState)
        builder.add_node("prepare", self.prepare)
        builder.add_node("search", self.search)
        builder.add_node("read", self.read)
        builder.add_node("finalize", self.finalize)
        builder.add_edge(START, "prepare")
        builder.add_conditional_edges("prepare", self.after_prepare,
                                      {"search": "search", "read": "read", "finalize": "finalize"})
        builder.add_conditional_edges("search", self.after_search,
                                      {"read": "read", "finalize": "finalize"})
        builder.add_edge("read", "finalize")
        builder.add_edge("finalize", END)
        return builder.compile()

    def prepare(self, state: WebRetrievalState) -> dict:
        task = RetrievalTask.model_validate(state["task"])
        if task.branch != "web":
            return {"terminal_status": "failed", "detail_code": "web_branch_required"}
        supplied, allowed = _urls(task.query)
        if supplied and not allowed:
            return {"terminal_status": "restricted", "detail_code": "official_url_required"}
        if allowed:
            candidates = [{"url": url, "title": url, "snippet": ""} for url in allowed]
            return {"tool_state": _tool_state(task, outbound_query="", allowed_urls=allowed,
                                               screening_context=None),
                    "candidates": candidates, "search_completed": False, "attempted_reads": 0}
        if not state.get("screening_context_present"):
            return {"terminal_status": "restricted",
                    "detail_code": "web_screening_context_required"}
        try:
            context = WebScreeningContext.model_validate(state.get("screening_context"))
        except ValidationError:
            return {"terminal_status": "failed",
                    "detail_code": "web_screening_context_invalid"}
        public_query = _public_query(task)
        tool_state = _tool_state(task, outbound_query=public_query, allowed_urls=[],
                                 screening_context=context)
        if not rag_agent._web_query_allowed(tool_state, public_query):
            return {"terminal_status": "restricted", "detail_code": "web_query_blocked"}
        return {"tool_state": tool_state,
                "candidates": [], "search_completed": False, "attempted_reads": 0}

    @staticmethod
    def after_prepare(state: WebRetrievalState) -> str:
        if state.get("terminal_status"):
            return "finalize"
        return "read" if state.get("candidates") else "search"

    def search(self, state: WebRetrievalState) -> dict:
        task = RetrievalTask.model_validate(state["task"])
        tool_state = dict(state["tool_state"])
        target = document_target.constraints(task.query)
        queries = [tool_state["outbound_query"]]
        # If the first query found nothing for a document the user named
        # explicitly, spend the existing second-search allowance on a short
        # object-shaped query instead of ending the branch at no_result.
        can_retry = (task.round_no == 1 and bool(target.get("doc_type"))
                     and len(queries) < rag_agent.web_limits()["searches_per_request"])
        if can_retry:
            focused = _public_query(task.model_copy(update={"round_no": 2}))
            if focused and focused != queries[0]:
                queries.append(focused)
        last = None
        for position, query in enumerate(queries):
            tool_state["outbound_query"] = query
            try:
                update = rag_agent.execute_tool(tool_state, self.target, self.budget,
                                                "web_search", {"query": query})
            except ModelError as error:
                status = "restricted" if error.code in _RESTRICTED else "failed"
                return {"tool_state": tool_state, "terminal_status": status,
                        "detail_code": error.code, "search_completed": True}
            tool_state = _apply_update(tool_state, update)
            output = update["output"]
            diagnostics = (_search_diagnostics(task, tool_state, output)
                           if output.get("search_diagnostics") is not None else None)
            last = {"tool_state": tool_state, "search_completed": True,
                    "search_diagnostics": diagnostics.model_dump() if diagnostics else None}
            if output.get("status") in {"blocked", "denied", "turn_limit_reached"}:
                code = "web_query_blocked" if output["status"] == "blocked" else "web_budget_exhausted"
                return {**last, "terminal_status": "restricted", "detail_code": code}
            if output.get("status") == "invalid_response":
                return {**last, "terminal_status": "failed",
                        "detail_code": "web_search_response_invalid"}
            if output.get("status") == "ok":
                return {**last, "candidates": _rank_candidates(output.get("results") or [], task)}
            # Only an empty first result is retried; a provider failure or a
            # domain/year filter is not a query-shape problem.
            retryable = diagnostics is None or diagnostics.failure_reason in {
                "provider_no_result", "no_accepted_candidate", None}
            if not retryable or position == len(queries) - 1:
                reason = diagnostics.failure_reason if diagnostics else None
                code = {
                    "provider_no_result": "web_provider_no_result",
                    "domain_filtered": "web_domain_filtered",
                    "year_filtered": "web_year_filtered",
                    "response_parse_failed": "web_search_response_invalid",
                    "no_accepted_candidate": "web_no_candidate",
                }.get(reason, "web_no_result")
                terminal = "failed" if reason == "response_parse_failed" else "no_result"
                return {**last, "terminal_status": terminal, "detail_code": code}
        return {**(last or {}), "terminal_status": "no_result",
                "detail_code": "web_no_result", "search_completed": True}

    @staticmethod
    def after_search(state: WebRetrievalState) -> str:
        if state.get("terminal_status") or not state.get("candidates"):
            return "finalize"
        return "read"

    def read(self, state: WebRetrievalState) -> dict:
        task = RetrievalTask.model_validate(state["task"])
        tool_state = dict(state["tool_state"])
        failure = None
        terminal = None
        detail = None
        attempted = int(state.get("attempted_reads") or 0)
        limits = rag_agent.web_limits()
        cache = tool_state.get("read_cache") or {}
        target = document_target.constraints(task.query)
        focus = set(_focus_items(task))
        candidates = state.get("candidates") or []
        has_match = any(
            document_target.candidate_status(
                str(candidate.get("title") or ""), str(candidate.get("url") or ""), target)[0]
            == "match"
            for candidate in candidates
        )
        # When the user named a versioned document and the first result set has
        # no match, do not burn all three reads on lookalike pages.  Keep one
        # read for the first evidence check, then let the bounded supplemental
        # round search the named object with the remaining slots.
        read_budget = (1 if target.get("doc_type") and target.get("ordinal") and not has_match
                       else limits["reads_per_request"])
        for candidate in candidates:
            # A cached page already contributed its evidence in the previous
            # round; re-reading it would spend one of the three read slots
            # without learning anything.
            if candidate.get("url") in cache:
                continue
            status, reasons = document_target.candidate_status(
                str(candidate.get("title") or ""), str(candidate.get("url") or ""), target)
            if status == "mismatch":
                # Explicit contradiction: spend the read slot on a candidate
                # that can still satisfy the named object instead.
                _log_selection(task, candidate, status, reasons, False, [])
                continue
            if attempted >= read_budget:
                if read_budget < limits["reads_per_request"]:
                    # Leave the remaining read slots to the supplemental round.
                    break
                terminal, detail = "restricted", "rag_turn_limit"
                break
            attempted += 1
            try:
                update = rag_agent.execute_tool(tool_state, self.target, self.budget,
                                                "read_url", {"url": candidate["url"]})
            except ModelError as error:
                if error.code in _RESTRICTED:
                    terminal, detail = "restricted", error.code
                    break
                failure = error.code
                _log_selection(task, candidate, status, reasons, True, [])
                continue
            tool_state = _apply_update(tool_state, update)
            output = update["output"]
            if output.get("status") in {"denied", "turn_limit_reached"}:
                terminal, detail = "restricted", "web_budget_exhausted"
                break
            if output.get("status") != "ok":
                _log_selection(task, candidate, status, reasons, True, [])
                continue
            records, covered = _evidence(tool_state)
            matched = any(
                _source_target({"title": record.source_identity,
                                "url": record.version_or_url}, target)[0] == "match"
                for record in records
            )
            _log_selection(task, candidate, status, reasons, True, sorted(focus & set(covered)))
            # Stop only after evidence covers the asked items *and* at least
            # one accepted page matches the named document object.  An
            # unknown-object page may be kept, but cannot by itself end the
            # read loop while a better candidate remains.
            if focus <= set(covered) and (matched or not target.get("doc_type")):
                break
        return {"tool_state": tool_state, "attempted_reads": attempted,
                "provider_failure": failure, "terminal_status": terminal,
                "detail_code": detail}

    def finalize(self, state: WebRetrievalState) -> dict:
        task = RetrievalTask.model_validate(state["task"])
        records, covered = _evidence(state.get("tool_state") or {})
        missing = [item for item in task.items if item not in covered]
        if records:
            detail = _detail("partial_coverage:unverified=", missing) if missing else "web_body_verified"
            result = BranchResult(task_id=task.task_id, status="hit",
                                  evidence=records, detail_code=detail,
                                  search_diagnostics=state.get("search_diagnostics"))
        else:
            status = state.get("terminal_status")
            if status not in {"no_result", "restricted", "failed"}:
                status = "failed" if state.get("provider_failure") else "no_result"
            detail = state.get("detail_code") or state.get("provider_failure")
            if not detail:
                detail = "web_body_unavailable" if state.get("attempted_reads") else "web_no_result"
            result = BranchResult(task_id=task.task_id, status=status,
                                  evidence=[], detail_code=detail,
                                  search_diagnostics=state.get("search_diagnostics"))
        return {"result": result.model_dump()}

    def invoke(self, task: RetrievalTask | dict, *,
               screening_context=_MISSING_SCREENING_CONTEXT) -> BranchResult:
        value = RetrievalTask.model_validate(task)
        context, blocked = _screening_preflight(value, screening_context)
        if blocked:
            return blocked
        context_present = screening_context is not _MISSING_SCREENING_CONTEXT
        try:
            # The session is branch-local and is reset even when a provider or
            # graph node raises.  It never widens model egress.
            with web_scope.session(self.target):
                final = self.graph.invoke({"task": value.model_dump(),
                                           "screening_context_present": context_present,
                                           "screening_context": context.model_dump() if context else None})
        except ModelError as error:
            status = "restricted" if error.code in _RESTRICTED else "failed"
            return BranchResult(task_id=value.task_id, status=status,
                                evidence=[], detail_code=error.code)
        return BranchResult.model_validate(final["result"])


def build_web_retrieval_subgraph(target, budget=None) -> WebRetrievalSubgraph:
    """Build the branch; production callers may omit ``budget``."""
    try:
        active_budget = budget or RagBudget(target)
    except BudgetError as error:
        raise ModelError(error.code) from None
    return WebRetrievalSubgraph(target, active_budget)


def retrieve_web_task(task: RetrievalTask | dict, target, budget=None, *,
                      screening_context=_MISSING_SCREENING_CONTEXT) -> BranchResult:
    """Convenience entry point used by a future parent ``Send`` node."""
    value = RetrievalTask.model_validate(task)
    _, blocked = _screening_preflight(value, screening_context)
    if blocked:
        return blocked
    try:
        # Invoke performs screening-context preflight before it opens the
        # branch-local network session or permits any Firecrawl search.
        return build_web_retrieval_subgraph(target, budget).invoke(
            value, screening_context=screening_context)
    except ModelError as error:
        status = "restricted" if error.code in _RESTRICTED else "failed"
        return BranchResult(task_id=value.task_id, status=status,
                            evidence=[], detail_code=error.code)
