"""Program-side target-document constraints derived from the user's question.

The intent model already reports the object, asked items and rewritten query.
This module only extracts explicit, question-scoped constraints (school, year,
degree level, document type and Chinese ordinal) and compares them with a
candidate title/URL.  It never invents a document and never treats missing
metadata as a contradiction.
"""
from __future__ import annotations

import re

_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

# Longer phrases first so "招生章程" is not reduced to "章程".
_DOC_TYPES = (
    ("招生章程", "招生章程"), ("招生简章", "招生简章"),
    ("专业目录", "专业目录"), ("报考点公告", "报考点公告"),
    ("章程", "章程"), ("简章", "简章"),
    ("通知", "通知"), ("公告", "公告"), ("须知", "须知"),
    ("办法", "办法"), ("细则", "细则"),
)
_ALL_DOC_WORDS = tuple(dict.fromkeys(word for _, word in _DOC_TYPES))
_ORDINAL = "一二三四五六七八九十"


def _normalize(value: str) -> str:
    return (str(value or "").replace("（", "(").replace("）", ")")
            .replace("：", ":").replace("，", ","))


def _number(text: str) -> int | None:
    text = text.strip()
    if text.isdigit():
        return int(text)
    if len(text) == 1 and text in _CN_NUM:
        return _CN_NUM[text]
    return None


def _ordinal(value: str) -> tuple[str, int] | None:
    text = _normalize(value)
    pattern = rf"(通知|公告|章程|简章|须知|办法|细则)\s*[（(]?\s*([{_ORDINAL}\d]{{1,3}})\s*[）)]?"
    match = re.search(pattern, text)
    if not match:
        return None
    number = _number(match.group(2))
    if number is None:
        return None
    return match.group(1), number


def constraints(query: str) -> dict:
    """Extract only explicit constraints; absence stays absent."""
    text = _normalize(query)
    years = sorted({int(value) for value in re.findall(r"20\d{2}", text)})
    doc_type = None
    doc_at = -1
    for phrase, canonical in _DOC_TYPES:
        index = text.find(phrase)
        if index >= 0:
            doc_type = canonical
            doc_at = index
            break
    # Degree belongs to the document when it sits next to the type phrase.
    # This avoids treating "已获硕士、博士学位的人员" (an applicant class)
    # as a doctoral-charter request.
    degree = None
    if doc_at >= 0:
        window = text[max(0, doc_at - 16):doc_at + len(doc_type) + 4]
        if "博士" in window:
            degree = "博士"
        elif "硕士" in window:
            degree = "硕士"
    if degree is None:
        degree = "博士" if "博士" in text else ("硕士" if "硕士" in text else None)
    ordinal = _ordinal(text)
    if ordinal and doc_type and ordinal[0] != doc_type:
        # "通知（四）" is the document type itself; keep the explicit word.
        doc_type = ordinal[0]
    query_terms = []
    if years:
        query_terms.extend(f"{year}年" for year in years)
    if degree:
        query_terms.append(degree)
    if doc_type:
        query_terms.append(doc_type)
    if ordinal:
        query_terms.append(f"{ordinal[0]}({ordinal[1]})")
    return {
        "years": years,
        "degree": degree,
        "doc_type": doc_type,
        "ordinal": ordinal,
        "query_terms": list(dict.fromkeys(query_terms)),
    }


def _cn_number(value: int) -> str:
    for word, number in _CN_NUM.items():
        if number == value:
            return word
    return str(value)


def focused_terms(query: str) -> list[str]:
    """Build a short, target-shaped query from explicit constraints.

    The first search may be dominated by a long natural-language sentence.  A
    supplemental search should carry the stable object instead: school, year,
    degree, document type and its ordinal.  No sample title, case id or URL is
    embedded here; every term comes from the user's own question.
    """
    target = constraints(query)
    terms = ["北京工业大学"]
    terms.extend(f"{year}年" for year in target.get("years") or [])
    if target.get("degree"):
        terms.append(str(target["degree"]))
    doc_type = target.get("doc_type")
    if doc_type:
        terms.append(str(doc_type))
    ordinal = target.get("ordinal")
    if ordinal:
        word, number = ordinal
        terms.append(f"{word}{_cn_number(number)}")
        terms.append(f"{word}（{_cn_number(number)}）")
    for topic in ("招生", "考试", "报名", "审核", "确认", "录取", "培养", "住宿", "材料"):
        if topic in str(query or ""):
            terms.append(topic)
    return list(dict.fromkeys(term for term in terms if term))


def _title_ordinal(title: str, doc_type: str) -> int | None:
    text = _normalize(title)
    pattern = rf"{re.escape(doc_type)}\s*[（(]?\s*([{_ORDINAL}\d]{{1,3}})\s*[）)]?"
    match = re.search(pattern, text)
    return _number(match.group(1)) if match else None


def candidate_status(title: str, url: str, target: dict) -> tuple[str, list[str]]:
    """Return match / unknown / mismatch plus machine-readable reasons.

    ``unknown`` means the title is missing metadata needed to confirm the
    object; it is not a contradiction and must not be rejected outright.
    """
    text = _normalize(" ".join((str(title or ""), str(url or ""))))
    reasons: list[str] = []

    degree = target.get("degree")
    if degree:
        others = [value for value in ("硕士", "博士") if value != degree and value in text]
        if others and degree not in text:
            reasons.append(f"degree_mismatch:{others[0]}")
        elif degree not in text:
            reasons.append("degree_unknown")

    doc_type = target.get("doc_type")
    if doc_type:
        if doc_type not in text:
            other = next((word for word in _ALL_DOC_WORDS
                          if word != doc_type and word in text), None)
            if other:
                reasons.append(f"document_type_mismatch:{other}")
            else:
                reasons.append("document_type_unknown")
        else:
            ordinal = target.get("ordinal")
            if ordinal and ordinal[0] == doc_type:
                found = _title_ordinal(text, doc_type)
                if found is not None and found != ordinal[1]:
                    reasons.append(f"document_version_mismatch:{found}")
                elif found is None:
                    reasons.append("document_version_unknown")

    years = target.get("years") or []
    if years:
        found_years = {int(value) for value in re.findall(r"20\d{2}", text)}
        if found_years and not found_years.intersection(years):
            reasons.append(f"year_mismatch:{sorted(found_years)[0]}")
        elif not found_years:
            reasons.append("year_unknown")

    hard = [reason for reason in reasons if not reason.endswith("_unknown")]
    if hard:
        return "mismatch", reasons
    if reasons:
        return "unknown", reasons
    return "match", reasons
