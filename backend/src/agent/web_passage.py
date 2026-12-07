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

_DATE = re.compile(
    r'\d{1,2}\s*月\s*\d{1,2}\s*日'
    r'|\d{4}\s*年\s*\d{1,2}\s*月'
    r'|\d{1,2}\s*[:：]\s*\d{2}'
)

_DATE_UNKNOWN = re.compile(r'另行(?:通知|公布|发布)?|待定|待通知|尚未公布|暂未公布|未公布')
_DATE_CLAUSE = re.compile(r'[，,。！？；;\n]+')
_SENTENCE_CLAUSE = re.compile(r'[。！？；;\n]+')
_DATE_PUBLICATION = re.compile(
    rf'(?:{_DATE.pattern})[^，,。！？；;\n]{{0,12}}(?:发布|印发|公布|更新|修订)'
    rf'|(?:发布|印发|公布|更新|修订)(?:日期|时间)?[^，,。！？；;\n]{{0,12}}(?:{_DATE.pattern})')

_STOP = set('请 请你 告诉 我 一下 相关 信息 介绍 可以 什么 哪些 需要 怎么 如何 是否 多少 几号 时候 时间'.split())

# A compound question asks several things ("报名时间 and 初试时间").  Each item
# needs its own evidence; one hit must not stand in for the rest.  The table is
# about the kind of fact, not about one page: same words, any university or year.
_ITEMS = (
    ('预报名时间', ('预报名',), 'date'),
    ('网上报名时间', ('网上报名', '正式报名', '报名时间', '报名日期',
                      '网上报名截止', '正式报名截止', '报名截止到',
                      '报名截止日期', '报名截止时间', '报名截止至'), 'date'),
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
        query_words = words
        if key == '初试时间' and '初试' in query and re.search(r'时间|日期|时段|哪天|何时|几点',query):
            query_words = words + ('初试',)
        if any(word in query for word in query_words):
            position = min(query.find(word) for word in query_words if word in query)
            if key not in {item['key'] for item in found}:
                found.append({'key': key, 'words': words, 'kind': kind, 'position': position})
    found.sort(key=lambda item: item['position'])
    items = [{'key': item['key'], 'words': item['words'], 'kind': item['kind']} for item in found]
    if not items:
        items = [{'key': '问题', 'words': tuple(_terms(query)) or (query[:20],), 'kind': 'text'}]
    return items


_ITEM_SPLIT = re.compile(
    r'(?:具体|最晚|分别|需要|人员|相关|有关|规定|要求|条件|材料|流程|方式|'
    r'时间|日期|时段|期间|年份|年限|哪些|哪两类|是否|计入|变化|表述|'
    r'情况|信息|问题|说明)'
)


def content_terms(value):
    """Content-bearing terms for an abstract item label.

    The intent model names facts ("初试费最晚缴纳时间"), while the page states
    them in prose ("初试费须于10月27日22:00前网上支付").  Requiring the label
    itself would discard a page that does answer the question, so match on the
    label's content segments (and their two-character terms) instead.  Generic
    question words are removed first so "时间" alone cannot claim coverage.
    """
    raw = squeeze(value)
    terms = set()
    # Keep acronyms whole, and split them before punctuation is stripped:
    # "MBA、MPA" must become mba/mpa, never the fused "mbampa".
    for token in re.findall(r'[A-Za-z]{2,}', raw):
        terms.add(token.lower())
    text = re.sub(r'[^\u4e00-\u9fff0-9A-Za-z]+', '', raw)
    for part in _ITEM_SPLIT.split(text):
        part = part.strip()
        if not part:
            continue
        for cjk in re.findall(r'[\u4e00-\u9fff]+', part):
            if len(cjk) < 2:
                continue
            terms.add(cjk)
            for size in (2, 3, 4):
                terms.update(cjk[index:index + size]
                             for index in range(len(cjk) - size + 1))
    return {term for term in terms if len(term) >= 2}


def _item_terms(item):
    values = [str(item.get('key') or ''), *[str(word) for word in item.get('words') or ()]]
    return content_terms(' '.join(values))


_GENERIC_ITEM_TERMS = {
    '报考', '条件', '要求', '人员', '本科', '毕业', '专科', '高职', '硕士',
    '博士', '研究生', '工作', '经验', '年限', '招生', '考试', '时间', '日期',
    '材料', '流程', '方式', '信息', '问题', '说明', '情况', '相关', '有关',
    '具体', '需要', '哪些', '是否', '学校', '专业', '学位', '学历',
}


_PROGRAM_MARKERS = {'mba', 'mpa', '教育管理', '工商管理', '公共管理'}


def _generic_composed(term):
    """True when a term is only a concatenation of generic admission words.

    ``本科毕业`` is generic for an application-condition item because both
    halves describe the applicant class, not the programme or the condition.
    A term with any distinctive remainder (``MBA``, ``培养校区``) is kept.
    """
    text = squeeze(term)
    if not text:
        return True
    reachable = [False] * (len(text) + 1)
    reachable[0] = True
    for start in range(len(text)):
        if not reachable[start]:
            continue
        for word in _GENERIC_ITEM_TERMS:
            if text.startswith(word, start):
                reachable[start + len(word)] = True
    return reachable[len(text)]


def _specific_terms(item):
    """Terms that identify *this* item rather than the admission topic.

    The intent model may name an abstract item such as "本科毕业人员报考
    MBA、MPA 所需工作经验年限".  Matching only "本科" or "人员" lets a
    registration paragraph stand in for an application-condition paragraph.
    """
    terms = {term for term in _item_terms(item)
             if term not in _GENERIC_ITEM_TERMS and not term.isdigit()
             and (term.isascii() or len(term) >= 3)
             and not _generic_composed(term)}
    return terms


_YEAR_EXPERIENCE = re.compile(
    r'\d+\s*年(?:以上)?[^。；\n]{0,10}(?:工作|经验)')


def _supported(block, item):
    """A block supports an item only when it states the asked fact.

    A heading that merely repeats the word ("初试") is not evidence of a date;
    the date item needs an actual date, and a text item needs a real sentence.
    For abstract text items, at least two item-specific terms must co-occur so
    a generic admission paragraph cannot satisfy an application-condition item.
    """
    canon = squeeze(block).lower()
    if item['kind'] == 'date':
        return _date_supported(block, item, _item_terms(item))
    if (not any(squeeze(word).lower() in canon for word in item.get('words') or ())
            and not any(term in canon for term in _item_terms(item))):
        return False
    if len(canon) < 20:
        return False
    if (any(cue in item['key'] for cue in ('年限', '经验', '工作'))
            and not _YEAR_EXPERIENCE.search(canon)):
        # "MBA 复试加试" mentions the programme but states no year count.
        return False
    specific = _specific_terms(item)
    if not specific:
        return True
    markers = specific & _PROGRAM_MARKERS
    if markers and not any(marker in canon for marker in markers):
        return False
    hits = sum(1 for term in specific if term in canon)
    return hits >= (2 if len(specific) >= 4 else 1)


def _date_groups(text):
    """Group a date with its immediately following clock time.

    ``10月27日22:00`` is one deadline, not two competing dates."""
    groups = []
    for match in _DATE.finditer(text):
        if groups and match.start() - groups[-1][-1].end() <= 4:
            groups[-1].append(match)
        else:
            groups.append([match])
    return groups


def _date_supported(block, item, terms=None):
    """Require the asked date and its subject to be explicitly associated.

    A date elsewhere in the paragraph (for example a document publication date)
    must not turn "报名时间另行通知" into positive date coverage.
    """
    subjects = set()
    for word in item.get('words') or ():
        subject = squeeze(word)
        if not subject:
            continue
        subjects.add(subject)
        stem = re.sub(r'(?:时间|日期|时段|安排)$', '', subject)
        if len(stem) >= 2:
            subjects.add(stem)
    fuzzy = (terms or _item_terms(item)) - subjects

    for clause in _DATE_CLAUSE.split(str(block or '')):
        canon = squeeze(clause)
        if (not canon
                or not (any(subject in canon for subject in subjects)
                        or any(term in canon for term in fuzzy))
                or not _DATE.search(clause) or _DATE_UNKNOWN.search(clause)):
            continue
        # A pre-registration clause must not satisfy a formal-registration
        # question merely because both contain "报名时间". Publication dates
        # are never evidence for the asked event, even when the event is named.
        if '预报名' in canon and not any('预报名' in word for word in item['words']):
            if not any(cue in canon for cue in ('网上报名', '正式报名')):
                continue
        if _DATE_PUBLICATION.search(clause):
            continue
        date = _DATE.pattern
        explicit = any(
            re.search(re.escape(subject)
                      + rf'[^，,。！？；;\n]{{0,12}}(?:为|定于|安排(?:在|于)|从|自|截止(?:至|到)?|于)'
                        rf'[^，,。！？；;\n]{{0,8}}(?:{date})', clause)
            or re.search(rf'(?:{date})[^，,。！？；;\n]{{0,20}}(?:开始|截止|进行)'
                         + rf'[^，,。！？；;\n]{{0,12}}{re.escape(subject)}', clause)
            for subject in (subjects | fuzzy))
        if explicit:
            return True
        if not _DATE_PUBLICATION.search(clause):
            return True

    # Prose often separates the subject from its date with a comma
    # ("须于网上报名截止时间（10月27日22:00）前，以网上支付方式缴纳初试费").
    # A clause-local match would miss that, so fall back to the sentence only
    # when it contains exactly one date; two dates in one sentence could belong
    # to different subjects and must not be cross-associated.
    for sentence in _SENTENCE_CLAUSE.split(str(block or '')):
        canon = squeeze(sentence)
        if (not canon
                or not (any(subject in canon for subject in subjects)
                        or any(term in canon for term in fuzzy))
                or _DATE_UNKNOWN.search(sentence)
                or _DATE_PUBLICATION.search(sentence)):
            continue
        if len(_date_groups(sentence)) != 1:
            continue
        if ('预报名' in canon and not any('预报名' in word for word in item['words'])
                and not any(cue in canon for cue in ('网上报名', '正式报名'))):
            continue
        return True

    # Preserve a common structured-page form: an item heading followed by a
    # date-only line. Publication/update dates remain excluded.
    lines = [line.strip() for line in str(block or '').splitlines() if line.strip()]
    for index, line in enumerate(lines[:-1]):
        if not (_heading(line)
                and any(subject in squeeze(line) for subject in (subjects | fuzzy))):
            continue
        following = lines[index + 1]
        following_canon = squeeze(following)
        if ('预报名' in following_canon
                and not any('预报名' in word for word in item['words'])
                and not any(cue in following_canon for cue in ('网上报名', '正式报名'))):
            continue
        if (_DATE.search(following)
                and not _DATE_UNKNOWN.search(following)
                and not _DATE_PUBLICATION.search(following)
                and not re.search(r'发布|印发|成文|更新|修订', following)):
            return True
    return False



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
        if not 0 <= index < len(blocks_):
            return False
        # One paragraph can support multiple requested facts. Reuse counts as
        # coverage without charging its bytes or section budget a second time.
        if index in chosen:
            return True
        if len(chosen) >= MAX_SECTIONS:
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
            group = [index]
            needs_count = any(cue in item['key'] for cue in ('年限', '经验', '工作'))
            has_marker = any(marker in squeeze(block) for marker in _PROGRAM_MARKERS)
            if (_heading(block) or (needs_count and has_marker
                                    and not re.search(r'\d+\s*年', block))
                    ) and index + 1 < len(blocks_):
                # A programme heading and its condition list are often split by
                # blank lines; the heading names MBA/MPA while a following block
                # carries the year counts, so they must count as one clause.
                group = [index]
                for follow in range(index + 1, min(index + 3, len(blocks_))):
                    group.append(follow)
            body = "\n".join(blocks_[i][2] for i in group)
            if not _supported(body, item):
                continue
            score = _score(body, set(item['words']) | terms, asks_time)
            candidates.append((score, index, group))
        candidates.sort(reverse=True)
        kept = []
        for score, index, group in candidates[:2]:
            if score <= 0 and kept:
                break
            if add(index, with_context=True):
                kept.append(index)
                for follow in group[1:]:
                    if add(follow):
                        kept.append(follow)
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
