"""Advisory item -> evidence matrix for answer generation.

The intent model asks for abstract items; a retrieval hit is not automatically
support for every item.  This module turns the returned records into a compact,
inspectable matrix before the answer model sees them. Text matching is only a
hint: failure to match an abstract item is not proof that the original cannot
answer it. Explicit document/version mismatches remain ineligible.
"""
import re

from agent.web_passage import content_terms, _supported, _date_groups


_ORDINAL = re.compile(r'(通知|章程|公告|简章|须知)\s*[（(]?\s*([一二三四五六七八九十]+)\s*[）)]?'
                      r'|第\s*([一二三四五六七八九十]+)\s*(?:号|版|次)')
_DATE_ITEM = re.compile(r'时间|日期|截止|期限|时段|年份|年限|何时|几号|哪一天|开始|结束')
_YEAR = re.compile(r'(?:19|20)\d{2}\s*年')
_GENERIC = set('人员 需要 工作 经验 年限 类别 表述 变化 是否 哪些 如何 处理 什么 相关 情况 信息 问题'.split())


def _kind(item):
    value = str(item or '')
    # "工作年限/经验年限" asks for a number of years, not a calendar date.
    # Keep it on the text path so the clause does not need a date literal.
    if ('工作' in value or '经验' in value) and '年' in value:
        if not re.search(r'时间|日期|截止|期限|时段|何时|几号|哪一天', value):
            return 'experience'
    return 'date' if _DATE_ITEM.search(value) else 'text'


def _core_terms(item):
    return {term for term in content_terms(item) if term not in _GENERIC}


def _ordinals(text):
    found = []
    for match in _ORDINAL.finditer(str(text or '')):
        found.append((match.group(1) or '第', match.group(2) or match.group(3)))
    return found


def _query_degree(text):
    """Degree level attached to the asked document, not every degree mentioned.

    A question may mention 博士 only as one eligibility category inside a 硕士
    charter query.  The degree that scopes the document is the one next to the
    document-type phrase.
    """
    text = str(text or '')
    for degree in ('硕士', '博士'):
        for match in re.finditer(degree, text):
            window = text[max(0, match.start() - 16):match.end() + 8]
            if any(word in window for word in ('招生', '章程', '简章', '须知', '专业目录')):
                return degree
    return None


def _document_reject(query_object, source_identity):
    """Reject a page whose document type/version cannot be the asked document.

    Only explicit document markers are used: a query that names a 章程 must not
    be answered from an 报考点公告, and a query that names 通知（四） must not be
    answered from 通知（三）.  No case IDs or answer text are involved.
    """
    query_object = str(query_object or '')
    title = str(source_identity or '')
    for document_type in ('章程', '简章', '须知'):
        if (document_type in query_object and document_type not in title
                and any(kind in title for kind in ('章程', '简章', '须知', '公告'))):
            return 'document_type_mismatch'
    degree = _query_degree(query_object)
    if degree and degree not in title:
        other = '博士' if degree == '硕士' else '硕士'
        if other in title:
            return 'document_type_mismatch'
    query_ordinals = _ordinals(query_object)
    title_ordinals = _ordinals(title)
    if query_ordinals and title_ordinals:
        query_type, query_no = query_ordinals[0]
        title_type, title_no = title_ordinals[0]
        if query_type == title_type and query_no != title_no:
            return 'document_version_mismatch'
    return None


def _sentences(text):
    return [part.strip() for part in re.split(r'(?<=[。！？；!?;])|\n+', str(text or ''))
            if part.strip()]


def _overlap(item, text):
    terms = content_terms(item)
    canon = ''.join(str(text or '').split())
    return sum(1 for term in terms if term in canon), terms


def _support_span(excerpt, item):
    """Pick the sentence that carries the asked item, preferring a dated one."""
    kind = _kind(item)
    core = _core_terms(item)
    best = None
    for sentence in _sentences(excerpt):
        score, terms = _overlap(item, sentence)
        if score == 0:
            continue
        if kind in ('text', 'experience'):
            score += 3 * sum(1 for term in core if term in ''.join(sentence.split()))
            if len(sentence) < 12:
                # Headings such as "（一）培养校区。" name the topic but do not
                # state it; use the following sentence when one is available.
                continue
            score += min(8, len(sentence) // 40)
        if kind == 'date':
            if not _date_groups(sentence):
                continue
            # Prefer the clause with the date purpose (统计/报名/确认...).
            for clause in re.split(r'[，,。！？；;\n]+', sentence):
                if _date_groups(clause) and _overlap(item, clause)[0]:
                    sentence = clause.strip()
                    break
        if best is None or score > best[0]:
            best = (score, sentence)
    return best[1] if best else None


def _candidate(query_object, item, row):
    excerpt = str(row.get('excerpt') or '')
    notes = row.get('media_notes') or []
    eval_text = excerpt + ('\n' + '\n'.join(str(note) for note in notes) if notes else '')
    reason = _document_reject(query_object, row.get('source_identity'))
    if reason:
        return None, reason
    probe = {'key': item, 'words': (str(item),), 'kind': _kind(item)}
    kind = _kind(item)
    if kind == 'date' and '年份' in str(item):
        # A year fact needs the event word and a four-digit year in one sentence,
        # not the full month-day pattern used by deadlines.
        sentences = [s for s in _sentences(eval_text) if _YEAR.search(s)]
        scored = sorted(((_overlap(item, s)[0], s) for s in sentences), reverse=True)
        if not scored or scored[0][0] == 0:
            return None, 'no_supporting_sentence'
        span = scored[0][1]
    else:
        if not _supported(eval_text, probe):
            return None, 'no_supporting_sentence'
        span = _support_span(eval_text, item)
        if not span:
            return None, 'no_supporting_sentence'
        if kind in ('text', 'experience'):
            core = _core_terms(item)
            matched = {term for term in core if term in ''.join(span.split())}
            if len(core) >= 2 and len(matched) < min(2, len(core)):
                return None, 'no_supporting_sentence'
    if not span:
        return None, 'no_supporting_sentence'
    return {
        'evidence_key': row.get('key'),
        'source_kind': row.get('source_kind'),
        'source_identity': row.get('source_identity'),
        'version_or_url': row.get('version_or_url'),
        'locator': row.get('locator'),
        'support_text': span[:600],
        'excerpt': excerpt[:1600],
        'status': 'covered',
    }, None


def build_answer_pack(query, query_object, asked_items, evidence, conflicts=None, *, summary=False):
    """Return a deterministic, JSON-serialisable item/evidence matrix."""
    asked = [str(item) for item in (asked_items or []) if str(item).strip()]
    rows = list(evidence or [])
    items = []
    used = set()
    covered = []
    missing = []
    for item in asked:
        supports = []
        reasons = []
        for row in rows:
            if summary and row.get('source_kind') != 'public_web':
                found, reason = ({'evidence_key': row['key'], 'source_kind': row['source_kind'],
                                  'locator': row['locator'], 'status': 'covered'}, None)
            else:
                found, reason = _candidate(query_object, item, row)
            if found:
                supports.append(found)
                used.add(found['evidence_key'])
            elif reason:
                reasons.append(reason)
        if not summary:
            supports.sort(key=lambda value: (
                0 if value.get('source_kind') == 'public_web' else 1,
                -_overlap(item, value['support_text'])[0]))
            supports = supports[:3]
        if supports:
            covered.append(item)
            status = 'covered'
        else:
            missing.append(item)
            status = 'missing'
        items.append({
            'item': item,
            'kind': _kind(item),
            'status': status,
            'supports': supports,
            'missing_reason': (
                None if supports else
                'document_type_or_version_mismatch'
                if any(r.startswith('document_') for r in reasons)
                else 'no_supporting_sentence'),
        })
    allowed = sorted({support['evidence_key'] for item in items
                      for support in item['supports'] if support.get('evidence_key')})
    return {
        'query': query,
        'query_object': query_object or '',
        'items': items,
        'covered_items': covered,
        'missing_items': missing,
        'allowed_evidence_keys': allowed,
        'admissible_evidence_keys': [row['key'] for row in rows
                                    if not _document_reject(query_object, row.get('source_identity'))],
        'unused_evidence_keys': [row.get('key') for row in rows if row.get('key') not in used],
        'conflicts': list(conflicts or []),
    }


def pack_allowed_keys(pack):
    return set((pack or {}).get('allowed_evidence_keys') or [])


def pack_unknowns(pack):
    """Human-readable gap list; no answer text and no fabricated fact."""
    out = []
    for item in (pack or {}).get('items') or []:
        if item.get('status') == 'missing':
            reason = ('所给资料不是题目指定的文件类型或版本'
                      if item.get('missing_reason') == 'document_type_or_version_mismatch'
                      else '所给原文没有直接支持该事项的句子')
            out.append(f"待核实：{item.get('item')}（{reason}）")
    return out
