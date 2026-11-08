"""Bounded passage selection for a fetched official page.

The tool keeps the whole page body for verification, but a model only needs the
sections that can answer the question.  Selecting heading-delimited sections
around the asked topic keeps later paragraphs (for example a registration
window that starts after 5000 characters) reachable without raising a fixed
prefix cap, and each selected passage carries its raw offsets so a citation can
be checked against the page rather than against its beginning.
"""
from __future__ import annotations

import re

# A single answer never needs the whole 12k page; keep a bounded window while
# still allowing several related sections plus their headings.
MAX_PASSAGE_CHARS = 6000
MAX_SECTIONS = 8

_HEADING = re.compile(
    r'^(?:#{1,6}\s|第[一二三四五六七八九十百]+[章节]|[一二三四五六七八九十]+[、.．]'
    r'|\d{1,2}[、.．]|（[一二三四五六七八九十]+）|\([一二三四五六七八九十]+\))')

_FACETS = {'报名': 14, '预报名': 14, '确认': 8, '缴费': 6, '初试': 8, '复试': 6,
           '条件': 6, '对象': 6, '材料': 4, '时间': 3, '日期': 3, '考试': 4}

_DATE = re.compile(r'\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}\s*年\s*\d{1,2}\s*月')

_STOP = set('请 请你 告诉 我 一下 相关 信息 介绍 可以 什么 哪些 需要 怎么 如何 是否 多少 几号 时候 时间'.split())

# A compound question asks several things ("报名时间 and 初试时间").  Each item
# needs its own evidence; one hit must not stand in for the rest.  The table is
# about the kind of fact, not about one page: same words, any university or year.
_ITEMS = (
    ('预报名时间', ('预报名',), 'date'),
    ('网上报名时间', ('网上报名', '报名时间', '报名日期'), 'date'),
    ('网上确认', ('网上确认', '确认时间', '现场确认'), 'date'),
    ('初试时间', ('初试时间', '初试日期', '考试时间'), 'date'),
    ('复试', ('复试',), 'date'),
    ('成绩查询', ('初试成绩', '成绩查询', '分数线', '国家线'), 'date'),
    ('报考条件', ('报考条件', '报名条件', '报考资格'), 'text'),
    ('报名材料', ('报名材料', '材料清单', '所需材料'), 'text'),
    ('准考证', ('准考证',), 'text'),
    ('费用', ('学费', '报名费', '考试费'), 'text'),
)


def items_for(query):
    """Split a question into the facts it asks for, in question order.

    Recognised kinds of fact are matched by their own wording; anything else
    falls back to the whole question as a single item, so a simple question is
    never expanded into artificial sub-questions."""
    query = str(query or '')
    found = []
    for key, words, kind in _ITEMS:
        if any(word in query for word in words):
            position = min(query.find(word) for word in words if word in query)
            if key not in {item['key'] for item in found}:
                found.append({'key': key, 'words': words, 'kind': kind, 'position': position})
    found.sort(key=lambda item: item['position'])
    items = [{'key': item['key'], 'words': item['words'], 'kind': item['kind']} for item in found]
    if not items:
        items = [{'key': '问题', 'words': tuple(_terms(query)) or (query[:20],), 'kind': 'text'}]
    return items


def _supported(block, item):
    """A block supports an item only when it states the asked fact.

    A heading that merely repeats the word ("初试") is not evidence of a date;
    the date item needs an actual date, and a text item needs a real sentence."""
    canon = squeeze(block)
    if not any(word in canon for word in item['words']):
        return False
    if item['kind'] == 'date':
        return bool(_DATE.search(block))
    return len(canon) >= 20



def squeeze(value):
    """Whitespace-insensitive projection used only for matching/verification."""
    return re.sub(r'\s+', '', str(value or ''))


def blocks(text):
    """Paragraph blocks with their offsets in ``text`` (blank lines separate)."""
    return [(match.start(), match.end(), match.group())
            for match in re.finditer(r'[^\n]+(?:\n(?!\s*\n)[^\n]+)*', text)]


def _heading(block):
    return bool(_HEADING.match(block.strip().splitlines()[0].strip()))


def _terms(query):
    from agent.grounded_qa import terms
    try:
        found = set(terms(query))
    except Exception:  # noqa: BLE001 - term extraction must never block reading
        found = set()
    found |= {facet for facet in _FACETS if facet in query}
    for token in re.findall(r'[\u4e00-\u9fff]{2,6}', str(query or '')):
        if token not in _STOP:
            found.add(token)
    return {token for token in found if token and token not in _STOP}


def _score(block, terms, asks_time):
    canon = squeeze(block)
    score = 3 * sum(1 for term in terms if term in canon)
    score += sum(weight for facet, weight in _FACETS.items() if facet in canon)
    if asks_time and _DATE.search(block):
        score += 6
    if asks_time and re.search(r'(?:报名|确认)[^\n]{0,40}(?:时间|日期|\d{1,2}\s*月)', block):
        score += 12
    return score


def select(text, query, *, limit=MAX_PASSAGE_CHARS, items=None):
    """Pick whole blocks around every asked item, keeping headings and context.

    Returns ``mode``: ``complete`` when the entire (short) page fits, ``selected``
    when only relevant sections are kept, ``unmatched`` when no section states
    anything the question asks.  ``spans`` are raw ``[start, end]`` offsets into
    ``text``; ``items`` reports, per asked fact, whether this page supports it.
    """
    text = str(text or '')
    asked = [dict(item) for item in (items or items_for(query))]
    if not text.strip():
        return {'text': '', 'spans': [], 'mode': 'unmatched', 'complete': False, 'sections': 0,
                'total': 0, 'truncated': False, 'query_terms': [], 'items': _uncovered(asked)}
    if len(text) <= limit:
        whole = [[0, len(text)]]
        return {'text': text, 'spans': whole, 'mode': 'complete', 'complete': True,
                'sections': 1, 'total': len(text), 'truncated': False,
                'query_terms': sorted(_terms(query)),
                'items': [dict(item, covered=_supported(text, item), spans=whole if _supported(text, item) else [])
                          for item in asked]}

    blocks_ = blocks(text)
    terms = _terms(query)
    asks_time = bool(re.search(r'(?:时间|日期|几号|哪天|何时|什么时候|截止|起止)', query))
    chosen, size, seen = set(), 0, set()
    item_spans = []

    def add(index, *, with_context=False):
        nonlocal size
        if not 0 <= index < len(blocks_) or index in chosen or len(chosen) >= MAX_SECTIONS:
            return False
        canon = squeeze(blocks_[index][2])
        if canon in seen:
            return False
        length = blocks_[index][1] - blocks_[index][0]
        if size + length > limit:
            return False
        chosen.add(index)
        seen.add(canon)
        size += length
        if with_context:
            for back in range(index - 1, max(-1, index - 4), -1):
                if _heading(blocks_[back][2]):
                    add(back)
                    break
        return True

    # Every asked fact gets its own best passage first, so a second item never
    # loses its section to the context of the first one.
    for item in asked:
        candidates = []
        for index, (start, end, block) in enumerate(blocks_):
            if not _supported(block, item):
                continue
            score = _score(block, set(item['words']) | terms, asks_time)
            candidates.append((score, index))
        candidates.sort(reverse=True)
        kept = []
        for score, index in candidates[:2]:
            if score <= 0 and kept:
                break
            if add(index, with_context=True):
                kept.append(index)
                add(index + 1)
        if kept:
            spans = [[blocks_[index][0], blocks_[index][1]] for index in sorted(kept)]
            item_spans.append(dict(item, covered=True, spans=spans))
        else:
            item_spans.append(dict(item, covered=False, spans=[]))

    # General context for the question (definitions, preconditions), bounded and
    # only while the passage still has room.  It never replaces an item's own
    # section.
    ranked = sorted(((index, _score(block, terms, asks_time))
                     for index, (_, _, block) in enumerate(blocks_)),
                    key=lambda pair: pair[1], reverse=True)
    for index, score in ranked[:3]:
        if score <= 0:
            break
        add(index, with_context=True)

    if not chosen:
        return {'text': '', 'spans': [], 'mode': 'unmatched', 'complete': False, 'sections': 0,
                'total': len(text), 'truncated': True, 'query_terms': sorted(terms),
                'items': item_spans}

    ordered = sorted(chosen)
    spans = []
    for index in ordered:
        start, end, _ = blocks_[index]
        if spans and start - spans[-1][1] <= 2:
            spans[-1][1] = end
        else:
            spans.append([start, end])
    excerpt = '\n\n'.join(text[start:end].strip() for start, end in spans)
    return {'text': excerpt, 'spans': spans, 'mode': 'selected', 'complete': False,
            'sections': len(ordered), 'total': len(text),
            'truncated': len(excerpt) < len(text), 'query_terms': sorted(terms),
            'items': item_spans}


def _uncovered(asked):
    return [dict(item, covered=False, spans=[]) for item in asked]


def coverage_line(result):
    """One user-facing sentence about which asked facts this page supports."""
    items = (result or {}).get('items') or []
    done = [item['key'] for item in items if item.get('covered')]
    missing = [item['key'] for item in items if not item.get('covered')]
    if not items:
        return ''
    parts = []
    if done:
        parts.append('已覆盖：' + '、'.join(done))
    if missing:
        parts.append('本页未见：' + '、'.join(missing))
    return '；'.join(parts) + '。'



def verify(text, excerpt, spans):
    """True when ``excerpt`` is exactly the concatenation of the stored spans.

    Comparison ignores whitespace so a page that renders digits with spaces still
    verifies against the same passage, while the excerpt itself stays verbatim.
    """
    if not excerpt or not isinstance(spans, list) or not spans:
        return False
    pieces = []
    for span in spans:
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            return False
        start, end = span
        if type(start) is not int or type(end) is not int or start < 0 or end > len(text) or end <= start:
            return False
        pieces.append(text[start:end])
    joined = squeeze(''.join(pieces))
    return bool(joined) and squeeze(excerpt) in joined and all(squeeze(piece) in squeeze(excerpt) for piece in pieces)


def covers(text, query):
    """True when the kept passage actually mentions the asked topic."""
    terms = _terms(query)
    canon = squeeze(text)
    if any(term in canon for term in terms):
        return True
    return any(facet in canon for facet in _FACETS if facet in query)
