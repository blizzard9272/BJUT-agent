"""Standalone local-retrieval subgraph for ``RetrievalTask(branch='local')``.

The parent graph owns dispatch, reducers and answer generation.  This module
only performs the current permission-checked local search/read path and returns
the frozen ``BranchResult`` contract.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import re
from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from agent import cloud_intent, grounded_qa
from integrations.embedding_client import EmbeddingError
from integrations.llm_client import ModelError
from retrieval.search import IndexUnavailable, evidence_validation_scope


class LocalRetrievalState(TypedDict, total=False):
    task: dict
    result: dict


_RESTRICTED_MARKERS = (
    "authorization_required", "budget_exhausted", "scope_denied",
    "material_denied", "calls_disabled", "space_egress_denied",
)
_RESTRICTED_CODES = {
    "space_mismatch", "space_policy_missing", "space_origin_denied",
    "space_override_denied", "simulated_notice_required",
}
_TIME_ITEM = re.compile(r"时间|日期|时段|哪天|何时|几点|起止|截止|截至|最晚")
_REGISTRATION_ITEM = re.compile(r"网上报名|网报|报名|报考|注册|申报")
_ONLINE_REGISTRATION = re.compile(r"网上报名|网报")
_PRE_REGISTRATION = re.compile(r"网上预报名|网报预报名|预报名")
_FORMAL_REGISTRATION = re.compile(r"正式网上报名|网上正式报名|正式报名")
_DATE_OR_CLOCK = re.compile(
    r"(?:20\d{2}\s*年\s*)?(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*月"
    r"(?:\s*(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*日|\s*(?:上旬|中旬|下旬|月初|月中|月底|初|中|底|末))?"
    r"|\d{1,2}\s*[./-]\s*\d{1,2}(?:\s*[./-]\s*\d{1,2})?"
    r"|\d{1,2}\s*[:：]\s*\d{2}"
)
_FACT_SPLIT = re.compile(r"[。！？；;\n，,()（）]+")
_UNRESOLVED_TIME = re.compile(
    r"另行(?:通知|公布|发布|说明)|待定|待通知|后续(?:通知|公布|发布)|"
    r"尚未(?:公布|发布|确定)|未(?:公布|发布|确定)|"
    r"以.{0,24}(?:为准|为依据)|见.{0,16}(?:章程|通知|公告)"
)
_TIME_RELATION = re.compile(r"时间|日期|时段|为|是|自|从|于|至|到|截止|截至|开始|安排|定于|开放|办理|进行")
_GENERIC_ITEM_WORDS = {
    "时间", "日期", "时段", "哪天", "何时", "几点", "起止", "截止", "截至", "最晚",
    "是什么", "什么", "情况", "信息", "详情", "要求",
}
# An item naming a checkable value (date, fee, eligibility, place, material,
# procedure) can never be reported as covered by mere topic overlap.  Everything
# else is a discovery/overview subject: a relevant activity or notice is useful
# evidence even when no single clause repeats the whole phrasing.
_FACT_ITEM = re.compile(
    r"时间|日期|时段|哪天|何时|几点|起止|截止|截至|最晚|"
    r"费用|金额|多少钱|收费|学费|报名费|押金|"
    r"资格|条件|对象|名额|人数|范围|材料|地点|地址|方式|流程|步骤"
)


def _compact(value: str) -> str:
    return re.sub(r"\s+|[\W_]", "", str(value or "").casefold())


def _clauses(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[。！？；;\n]+", text or "") if part.strip()]


def _fact_segments(text: str) -> list[str]:
    """Split coordinated facts so a date cannot leak across comma boundaries."""
    return [part.strip() for part in _FACT_SPLIT.split(text or "") if part.strip()]


def _anchors(item: str) -> list[str]:
    value = item
    for word in _GENERIC_ITEM_WORDS:
        value = value.replace(word, " ")
    from retrieval.search import tokens
    anchors = tokens(value)
    if anchors:
        return list(dict.fromkeys(anchors))
    compact = _compact(value)
    return [compact] if compact else []


def _registration_pattern(item: str, segment: str) -> re.Pattern | None:
    """Bind pre-registration, formal registration and generic registration separately."""
    if _PRE_REGISTRATION.search(item):
        return _PRE_REGISTRATION
    if _FORMAL_REGISTRATION.search(item):
        return _FORMAL_REGISTRATION
    if _ONLINE_REGISTRATION.search(item):
        if _PRE_REGISTRATION.search(segment) and not _FORMAL_REGISTRATION.search(segment):
            return None
        return re.compile(r"网上报名|网报|正式报名")
    if _PRE_REGISTRATION.search(segment) and not _FORMAL_REGISTRATION.search(segment):
        return None
    return _REGISTRATION_ITEM


def _topic_pattern(item: str, anchors: list[str]) -> re.Pattern | None:
    """Locate the non-temporal subject that a date must qualify."""
    subject = item
    for word in _GENERIC_ITEM_WORDS:
        subject = subject.replace(word, " ")
    subject = re.sub(r"\s+", "", subject)
    if subject:
        return re.compile(re.escape(subject))
    if anchors:
        return re.compile("|".join(re.escape(anchor) for anchor in anchors))
    return None


def _is_publication_date(segment: str, date: re.Match) -> bool:
    """Reject the date of publishing a document, not a date the document states."""
    before = segment[max(0, date.start() - 18):date.start()]
    after = segment[date.end():min(len(segment), date.end() + 14)]
    published_after_date = re.match(
        r"\s*(?:由.{0,8})?(?:发布|公布|印发|更新|修订|颁布|出台|制定)", after)
    publication_label_before_date = re.search(
        r"(?:发布|公布|印发|更新|修订|颁布|出台|制定)(?:日期|时间)?\s*(?:为|是|于)\s*$",
        before)
    return bool(published_after_date or publication_label_before_date)


def _date_bound_to(pattern: re.Pattern, segment: str) -> bool:
    """Require a usable date to be locally related to the requested subject."""
    if _UNRESOLVED_TIME.search(segment):
        return False
    phases = list(pattern.finditer(segment))
    if not phases:
        return False
    for date in _DATE_OR_CLOCK.finditer(segment):
        if _is_publication_date(segment, date):
            continue
        for phase in phases:
            if phase.end() <= date.start():
                between = segment[phase.end():date.start()]
            elif date.end() <= phase.start():
                between = segment[date.end():phase.start()]
            else:
                between = ""
            if len(between) <= 28 and (len(between) <= 4 or _TIME_RELATION.search(
                    between + segment[date.end():date.end() + 8])):
                return True
    return False


def item_supported(item: str, excerpt: str) -> bool:
    """Conservatively identify direct support, not a topical mention.

    In particular, a sentence saying that an online-registration time exists
    or will be announced does not cover a request for the actual date.  A date
    or clock value must occur in the same clause as the registration phase.
    """
    item = str(item or "").strip()
    if not item or not excerpt:
        return False
    item_compact = _compact(item)
    anchors = _anchors(item)

    def topical(clause: str) -> bool:
        compact = _compact(clause)
        if item_compact and item_compact in compact:
            return True
        return bool(anchors) and all(anchor in compact for anchor in anchors)

    if _TIME_ITEM.search(item):
        for segment in _fact_segments(excerpt):
            if _REGISTRATION_ITEM.search(item):
                pattern = _registration_pattern(item, segment)
                if pattern is not None and _date_bound_to(pattern, segment):
                    return True
                continue
            pattern = _topic_pattern(item, anchors)
            if topical(segment) and pattern is not None and _date_bound_to(pattern, segment):
                return True
        return False
    return any(topical(clause) for clause in _clauses(excerpt))


def item_kind(item: str) -> str:
    """Classify one atomic item without matching new sample phrasings.

    ``fact`` items name a checkable value, so only direct textual support may
    count as coverage.  ``subject`` items name a topic, activity or document;
    for those, a relevant body is usable evidence even when the item's whole
    wording never appears in one sentence.
    """
    value = str(item or "").strip()
    return "fact" if _FACT_ITEM.search(value) or re.search(r"\d", value) else "subject"


def item_status(item: str, excerpt: str) -> str:
    """Return ``covered``/``partial``/``related``/``missing`` for one item.

    ``item_supported`` stays the only definition of direct support.  Everything
    else is an explicit weaker relation, so a related notice is kept as evidence
    without ever being reported as proving the asked fact.
    """
    if item_supported(item, excerpt):
        return "covered"
    anchors = _anchors(item)
    if not anchors:
        return "missing"
    compact = _compact(excerpt)
    hits = [anchor for anchor in anchors if anchor in compact]
    if not hits:
        return "missing"
    if item_kind(item) == "fact":
        # The subject is present but the value (date/fee/eligibility) is not.
        return "partial"
    if len(hits) == len(anchors):
        return "partial"
    return "related"


def _vectors_enabled(target: Path) -> bool:
    """Mirror the existing local-search vector policy without widening scope."""
    from retrieval.cloud_retrieval import enabled as cloud_vectors
    from security.cloud_scope import configuration as cloud_configuration
    return not bool(cloud_configuration(target)) or cloud_vectors(target)


def _restricted(code: str) -> bool:
    return code in _RESTRICTED_CODES or any(marker in code for marker in _RESTRICTED_MARKERS)


# A missing, unaffordable or unapproved query embedding is an index-coverage
# gap, not a scope violation: keyword retrieval stays entirely local, so the
# task must degrade instead of reporting the material itself as restricted.
_VECTOR_GAP_MARKERS = (
    "authorization_required", "budget_exhausted", "material_denied",
    "input_limit", "scope_mismatch", "embedding_uncertain", "index_unavailable",
)
_VECTOR_GAP_CODES = {"embedding_not_configured", "embedding_disabled"}


def _vector_gap(code: str) -> bool:
    return code in _VECTOR_GAP_CODES or any(marker in code for marker in _VECTOR_GAP_MARKERS)


def _failure(task_id: str, status: str, code: str) -> cloud_intent.BranchResult:
    return cloud_intent.BranchResult(task_id=task_id, status=status, evidence=[], detail_code=code[:120])


def _embedding_degraded(update: dict) -> bool:
    output = update.get("output") or {}
    if output.get("embedding_status") == "degraded":
        return True
    return any(row.get("embedding_status") == "degraded"
               for row in (update.get("retrieval_pipeline") or []) if isinstance(row, dict))


def _source_version(read: dict, target: Path) -> tuple[str, str, str]:
    hit = read.get("_base_hit") or {}
    document_id = read.get("document_id") or hit.get("document_id")
    from persistence.asset_store import child_version
    version = child_version(target, document_id)
    if version:
        identity = f"asset:{version['asset_id']};document:{document_id}"
        current = f"asset-version:{version['id']};sha256:{version['original_sha256']}"
        return "attachment", identity, current
    if hit.get("source_kind") == "file":
        # An ordinary upload is a standalone document, not a portal asset.
        # Only child documents with an actual asset version take the attachment
        # path above; uploaded files use the same fingerprint/status contract as
        # other local documents.
        return ("local_document", f"document:{document_id}",
                f"content:{read['content_fingerprint']};status:{read.get('status_revision', 0)}")
    if read.get("portal_revision") is not None:
        return ("local_document", f"portal-document:{document_id}",
                f"portal-revision:{read['portal_revision']};fingerprint:{read['portal_fingerprint']}")
    return ("local_document", f"document:{document_id}",
            f"content:{read['content_fingerprint']};status:{read.get('status_revision', 0)}")


def _locator(read: dict) -> str:
    locator = str(read.get("locator") or "").strip()
    page = read.get("page_number")
    if page is not None and f"第{page}页" not in locator:
        locator = f"物理第{page}页" + (f"；{locator}" if locator else "")
    if not locator and read.get("offset") is not None and read.get("end") is not None:
        locator = f"正文字符{read['offset'] + 1}—{read['end']}"
    return locator or "已校验原文片段"


def _evidence(update: dict, task: cloud_intent.RetrievalTask, target: Path) -> list[cloud_intent.EvidenceRecord]:
    from persistence import asset_store, storage
    from retrieval import media_caption_index

    merged: dict[tuple, dict] = {}
    doc_bodies: dict[int, str] = {}
    media_enabled = target is not None and asset_store.available(target)
    for read in (update.get("expanded_reads") or {}).values():
        excerpt = str(read.get("excerpt") or "")
        if not task.reading:
            excerpt = excerpt.strip()
        hit = read.get("_base_hit") or {}
        doc_id = read.get("document_id") or hit.get("document_id")
        media_notes: list[str] = []
        if media_enabled and isinstance(doc_id, int):
            if doc_id not in doc_bodies:
                doc_bodies[doc_id] = (storage.get_document(target, doc_id) or {}).get("body") or ""
            media_notes = media_caption_index.notes_for_span(
                target,
                doc_id,
                doc_bodies[doc_id],
                char_start=read.get("offset") if read.get("page_number") is None else None,
                char_end=read.get("end") if read.get("page_number") is None else None,
                locator=str(read.get("locator") or ""),
                excerpt=excerpt,
            )[:6]
        eval_excerpt = excerpt + ("\n" + "\n".join(media_notes) if media_notes else "")
        statuses = {item: item_status(item, eval_excerpt) for item in task.items}
        kept = {item: status for item, status in statuses.items() if status != "missing"}
        # Related or partially covering bodies stay as evidence; only a body with
        # no relation to any asked item is dropped here.
        if not kept and read.get('strategy') not in {'summary_section', 'evidence_context'}:
            continue
        if read.get('strategy') == 'summary_section':
            statuses = {item: 'covered' for item in task.items}
            kept = statuses
        covered = [item for item, status in kept.items() if status == "covered"]
        related = [item for item, status in kept.items() if status != "covered"]
        coverage = [{"item": item, "status": status} for item, status in statuses.items()]
        source_kind, identity, current = _source_version(read, target)
        fingerprint = read.get("excerpt_sha256") or sha256(excerpt.encode("utf-8")).hexdigest()
        locator = _locator(read)
        key = (source_kind, identity, current, locator, fingerprint)
        if key in merged:
            merged[key]["covered_items"] = list(dict.fromkeys(merged[key]["covered_items"] + covered))
            merged[key]["related_items"] = list(dict.fromkeys(merged[key]["related_items"] + related))
            merged[key]["coverage"] = cloud_intent.merge_coverage(
                merged[key]["coverage"], coverage)
            if media_notes:
                merged[key]["media_notes"] = list(dict.fromkeys([*(merged[key].get("media_notes") or []), *media_notes]))[:6]
            continue
        merged[key] = {
            "source_kind": source_kind, "source_identity": identity,
            "version_or_url": current, "locator": locator,
            "page_number": read.get("page_number"), "excerpt": excerpt[:4000],
            "covered_items": covered, "related_items": related, "coverage": coverage,
            "fingerprint": fingerprint,
            **({"media_notes": media_notes} if media_notes else {}),
        }
        if task.reading:
            merged[key]['offsets'] = [read['offset'], read['end']]
            merged[key]['context_only'] = read.get('strategy') == 'evidence_context'
    return [cloud_intent.EvidenceRecord.model_validate(value) for value in list(merged.values())[:24]]


def retrieve_local_task(
    task: cloud_intent.RetrievalTask | dict,
    target: Path,
    *,
    searcher: Callable | None = None,
    use_vectors: bool | None = None,
) -> cloud_intent.BranchResult:
    """Execute one local task and always bind its terminal result to ``task_id``."""
    task = cloud_intent.RetrievalTask.model_validate(task)
    if task.branch != "local":
        raise ValueError("local_branch_required")
    target = Path(target)
    searcher = searcher or grounded_qa.search_and_read
    options = {}
    if task.reading:
        options = {'evidence_mode': True, 'constraint_query': task.reading.original_query,
                   'summary_query': task.reading.summary, 'document_ids': task.reading.document_ids}
    vectors = False if options else (_vectors_enabled(target) if use_vectors is None else bool(use_vectors))
    embedding_fallback = False
    try:
        with evidence_validation_scope():
            update = searcher(task.query, target, use_vectors=vectors, required_items=task.items, **options)
            evidence = _evidence(update, task, target)
    except EmbeddingError as error:
        if _restricted(error.code) and not _vector_gap(error.code):
            return _failure(task.task_id, "restricted", error.code)
        embedding_fallback = True
        try:
            with evidence_validation_scope():
                update = searcher(task.query, target, use_vectors=False, required_items=task.items)
                evidence = _evidence(update, task, target)
        except Exception as fallback_error:  # Converted below; no provider text escapes.
            code = getattr(fallback_error, "code", "local_retrieval_failed")
            return _failure(task.task_id, "restricted" if _restricted(code) else "failed", code)
    except ModelError as error:
        return _failure(task.task_id, "restricted" if _restricted(error.code) else "failed", error.code)
    except IndexUnavailable:
        return _failure(task.task_id, "failed", "local_index_unavailable")
    except (OSError, ValueError, TypeError, KeyError):
        return _failure(task.task_id, "failed", "local_retrieval_failed")

    diagnostics = next(iter(update.get('retrieval_pipeline') or []), None) if options else None
    if not evidence:
        reads = bool((update.get("expanded_reads") or {}))
        code = "local_items_unsupported" if reads else "local_no_result"
        if embedding_fallback or _embedding_degraded(update):
            code += "_embedding_degraded"
        return _failure(task.task_id, "no_result", code).model_copy(update={'local_diagnostics': diagnostics})
    covered = {item for record in evidence for item in record.covered_items}
    partial = any(item not in covered for item in task.items)
    degraded = embedding_fallback or _embedding_degraded(update)
    if not covered:
        # Only topical candidates were found: report that explicitly instead of
        # discarding them, and never label them as direct support.
        detail = "local_related_candidates_embedding_degraded" if degraded else "local_related_candidates"
    else:
        detail = ("local_partial_coverage_embedding_degraded" if partial and degraded else
                  "local_partial_coverage" if partial else
                  "local_embedding_degraded" if degraded else None)
    return cloud_intent.BranchResult(task_id=task.task_id, status="hit", evidence=evidence,
                                     detail_code=detail, local_diagnostics=diagnostics)


def build_local_retrieval_subgraph(
    target: Path,
    *,
    searcher: Callable | None = None,
    use_vectors: bool | None = None,
):
    """Compile the independently callable one-branch LangGraph subgraph."""
    target = Path(target)

    def retrieve(state: LocalRetrievalState) -> dict:
        result = retrieve_local_task(state["task"], target, searcher=searcher,
                                     use_vectors=use_vectors)
        return {"result": result.model_dump()}

    builder = StateGraph(LocalRetrievalState)
    builder.add_node("retrieve_local", retrieve)
    builder.add_edge(START, "retrieve_local")
    builder.add_edge("retrieve_local", END)
    return builder.compile()


def run_local_retrieval(
    task: cloud_intent.RetrievalTask | dict,
    target: Path,
    *,
    searcher: Callable | None = None,
    use_vectors: bool | None = None,
) -> cloud_intent.BranchResult:
    """Convenience handoff for callers that do not already own a parent graph."""
    task = cloud_intent.RetrievalTask.model_validate(task)
    state = build_local_retrieval_subgraph(target, searcher=searcher,
                                           use_vectors=use_vectors).invoke(
        {"task": task.model_dump()})
    return cloud_intent.BranchResult.model_validate(state["result"])
