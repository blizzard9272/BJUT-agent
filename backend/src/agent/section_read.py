"""Bounded, version-checked reads for complete lists in personal sources."""
from __future__ import annotations

import hashlib
import re
import unicodedata


MAX_FULL_DOCUMENT_CHARS = 5_000
MAX_RELATED_SECTION_CHARS = 5_000

_LIST_MARKER = re.compile(r"(?m)^[ \t]*(\d{1,2})(?:、|．|[)）]|\.(?!\d))[ \t]*")
_SECTION_HEAD = re.compile(r"^(?:第.{1,12}[章节部分]|[一二三四五六七八九十]+[、．.]|附件|其他事项|注意事项|会议(?:时间|地点|安排|要求)|工作(?:要求|安排)|联系(?:人|方式)|报到(?:时间|地点)|有关要求|参会须知|会议议程)(?:\s*[:：])?")
_EXHAUSTIVE = re.compile(r"完整|全部|所有|逐项|逐條|逐条|逐一|一一|列出|列举|列舉|罗列|逐个")
_ENUMERATION_SUBJECT = re.compile(r"人员|參会|参会|出席|参加|參加|部门|部門|类别|類別|范围|範圍|名单|名單|对象|對象|事项|事項|步骤|步驟|条件|條件")
_EXPLICIT_ENUMERATION = re.compile(r"都有谁|都有誰|都有哪些|分别有哪些|分別有哪些|哪些人|哪些人员|哪些人員")


def needs_complete_read(query: str) -> bool:
    """Recognize exhaustive-list requests without tying behavior to one title."""
    value = re.sub(r"\s+", "", query or "")
    if not value:
        return False
    if _EXHAUSTIVE.search(value):
        return True
    return bool(_EXPLICIT_ENUMERATION.search(value) and _ENUMERATION_SUBJECT.search(value))


def _terms(value: str) -> set[str]:
    try:
        from retrieval.search import tokens
        return set(tokens(value))
    except Exception:
        return {term for term in re.findall(r"[\u4e00-\u9fff]{2,}|[a-zA-Z0-9]{2,}", value.casefold())}


def _clean_item(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _list_end_after_last_item(text: str, start: int, hard_end: int) -> int:
    """Stop before a following section heading while retaining wrapped item text."""
    tail = text[start:hard_end]
    for match in re.finditer(r"\n[ \t]*\n[ \t]*(?=[^\n])", tail):
        following = tail[match.end():].splitlines()[0].strip()
        if _SECTION_HEAD.match(following):
            return start + match.start()
    return hard_end


def numbered_list_groups(text: str) -> list[dict]:
    """Return consecutive Arabic-numbered list groups, keeping continuation lines."""
    markers = list(_LIST_MARKER.finditer(text or ""))
    if not markers:
        return []
    runs: list[list[re.Match]] = []
    current: list[re.Match] = []
    previous: int | None = None
    for marker in markers:
        number = int(marker.group(1))
        if current and number != (previous or 0) + 1:
            runs.append(current)
            current = []
        current.append(marker)
        previous = number
    if current:
        runs.append(current)

    groups = []
    for run_index, run in enumerate(runs):
        if len(run) < 2:
            continue
        hard_end = runs[run_index + 1][0].start() if run_index + 1 < len(runs) else len(text)
        group_end = _list_end_after_last_item(text, run[-1].start(), hard_end)
        items = []
        for index, marker in enumerate(run):
            end = run[index + 1].start() if index + 1 < len(run) else group_end
            item = _clean_item(text[marker.end():end])
            if item:
                items.append({'number': int(marker.group(1)), 'text': item})
        if len(items) >= 2:
            start = run[0].start()
            end = group_end
            before = text[:start].rstrip()
            heading = before.splitlines()[-1].strip() if before else ''
            if len(heading) > 120 or _LIST_MARKER.match(heading):
                heading = ''
            groups.append({'start': start, 'end': end, 'items': items, 'heading': heading})
    return groups


def _group_score(group: dict, query: str, title: str) -> int:
    terms = _terms(query)
    text = group['heading'] + ' ' + ' '.join(item['text'] for item in group['items'])
    present = sum(1 for term in terms if term in text)
    title_present = sum(1 for term in terms if term in title)
    return present * 2 + title_present


def select_related_excerpt(body: str, query: str, title: str = '') -> dict:
    """Read a short source whole, otherwise read one bounded matching section/list."""
    body = (body or '').replace('\r\n', '\n').replace('\r', '\n').replace('\x00', '')
    groups = numbered_list_groups(body)
    if len(body) <= MAX_FULL_DOCUMENT_CHARS:
        return {'excerpt': body, 'strategy': 'whole_document', 'locator': '全文',
                'complete': True, 'required_items': _best_group(groups, query, title)}

    if groups:
        group = max(groups, key=lambda item: (_group_score(item, query, title), -item['start']))
        score = _group_score(group, query, title)
        if score > 0:
            start, end = group['start'], group['end']
            excerpt_start = start
            if group['heading']:
                heading_start = body.rfind(group['heading'], 0, start)
                if heading_start >= 0:
                    excerpt_start = heading_start
            excerpt = body[excerpt_start:end].strip()
            if len(excerpt) <= MAX_RELATED_SECTION_CHARS:
                return {'excerpt': excerpt, 'strategy': 'related_list', 'locator': '完整相关列表',
                        'complete': True, 'required_items': group['items']}
            return {'excerpt': excerpt[:MAX_RELATED_SECTION_CHARS], 'strategy': 'related_list',
                    'locator': '相关列表（超出本轮读取上限）', 'complete': False, 'required_items': []}

    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", body) if part.strip()]
    query_terms = _terms(query)
    scored = [(sum(1 for term in query_terms if term in part), index, part)
              for index, part in enumerate(paragraphs)]
    score, index, paragraph = max(scored, default=(0, 0, ''))
    if score:
        start = max(0, index - 1)
        end = min(len(paragraphs), index + 2)
        excerpt = '\n\n'.join(paragraphs[start:end])
        if len(excerpt) <= MAX_RELATED_SECTION_CHARS:
            return {'excerpt': excerpt, 'strategy': 'related_section', 'locator': '相关章节',
                    'complete': True, 'required_items': []}
        return {'excerpt': excerpt[:MAX_RELATED_SECTION_CHARS], 'strategy': 'related_section',
                'locator': '相关章节（超出本轮读取上限）', 'complete': False, 'required_items': []}
    return {'excerpt': '', 'strategy': 'not_found', 'locator': '', 'complete': False, 'required_items': []}


def _best_group(groups: list[dict], query: str, title: str) -> list[dict]:
    if not groups:
        return []
    best = max(groups, key=lambda item: (_group_score(item, query, title), -item['start']))
    return best['items'] if _group_score(best, query, title) > 0 else []


def normalized_for_coverage(value: str) -> str:
    return ''.join(character.casefold() for character in value
                   if not character.isspace() and not unicodedata.category(character).startswith('P'))


def missing_list_items(answer: str, required_items: list[dict]) -> list[dict]:
    normalized_answer = normalized_for_coverage(answer)
    return [item for item in required_items
            if normalized_for_coverage(item['text']) not in normalized_answer]


def body_sha256(body: str) -> str:
    return hashlib.sha256((body or '').encode('utf-8')).hexdigest()


def validate_snapshot(read: dict, document: dict) -> bool:
    """Check a section read against the current exact document body/version."""
    if not document or not document.get('enabled'):
        return False
    if document.get('id') != read.get('document_id'):
        return False
    if document.get('content_fingerprint') != read.get('content_fingerprint'):
        return False
    if document.get('status_revision', 0) != read.get('status_revision', 0):
        return False
    body = document.get('body') or ''
    excerpt = read.get('excerpt') or ''
    return body_sha256(body) == read.get('body_sha256') and body_sha256(excerpt) == read.get('excerpt_sha256') and excerpt in body


def _portal_fingerprint(notice: dict) -> str:
    from persistence.portal_store import content_fingerprint
    return content_fingerprint(
        notice['title'], notice['body'], notice['normalized_url'], notice.get('department'), notice['category'],
        notice.get('first_published_at').isoformat() if notice.get('first_published_at') else None,
        notice.get('latest_published_at').isoformat() if notice.get('latest_published_at') else None,
        list_published_at=notice.get('list_published_at').isoformat() if notice.get('list_published_at') else None,
        first_published_at_raw=notice.get('first_published_at_raw'),
        latest_published_at_raw=notice.get('latest_published_at_raw'))


def portal_fingerprints(notice: dict) -> set[str]:
    """Recompute supported historic hashes; never trust a stored hash alone."""
    from persistence.portal_store import legacy_content_fingerprint, previous_content_fingerprint
    return {_portal_fingerprint(notice), previous_content_fingerprint(
        notice['title'],notice['body'],notice['normalized_url'],notice.get('department'),notice['category']),
        legacy_content_fingerprint(notice['title'],notice['body'],notice['normalized_url'],
            notice.get('department'),notice['category'],
            notice.get('first_published_at').isoformat() if notice.get('first_published_at') else None,
            notice.get('latest_published_at').isoformat() if notice.get('latest_published_at') else None,
            list_published_at=notice.get('list_published_at').isoformat() if notice.get('list_published_at') else None,
            first_published_at_raw=notice.get('first_published_at_raw'),
            latest_published_at_raw=notice.get('latest_published_at_raw'))}


def read_best_candidate(query: str, local: dict, target) -> dict | None:
    """Expand only the highest-ranked already-retrieved document."""
    from retrieval.search import validate_evidence
    from persistence.storage import get_document
    from integrations.local_model import evidence_allowed

    if not local:
        return None
    alias, hit = next(iter(local.values()))
    validate_evidence({'hits': [hit]}, target)
    document = get_document(target, hit['document_id'])
    if not document or not document.get('enabled') or not evidence_allowed(target, document):
        raise ValueError('section_source_unavailable')
    document['status_revision'] = hit.get('status_revision', 0)
    selected = select_related_excerpt(document.get('body') or '', query, document.get('title') or '')
    read = {
        'citation_key': alias, 'document_id': document['id'], 'title': document['title'],
        'content_fingerprint': hit['content_fingerprint'], 'status_revision': hit.get('status_revision', 0),
        'space_id': hit.get('space_id'), 'body_sha256': body_sha256(document.get('body') or ''),
        'excerpt': selected['excerpt'], 'excerpt_sha256': body_sha256(selected['excerpt']),
        'strategy': selected['strategy'], 'locator': selected['locator'], 'complete': selected['complete'],
        'required_items': selected['required_items'], '_base_hit': dict(hit),
    }
    from persistence.portal_store import get_notice
    notice = get_notice(target, document['id'])
    if notice:
        read['portal_fingerprint'] = _portal_fingerprint(notice)
        read['portal_revision'] = notice['revision']
    validate_read(read, target)
    return read


def read_documents(query: str, local: dict, target) -> dict:
    """Always load full current parent documents; split without dropping text.

    Every segment has its original paragraph/page citation and a versioned
    snapshot. No exhaustive-intent test gates this operation.
    """
    from retrieval.search import load_snapshot
    from persistence.storage import get_document
    from documents.pdf_documents import document_pages
    reads = {}
    seen = set()
    _, _, rows, _ = load_snapshot(target)
    for _, hit in local.values():
        if hit['document_id'] in seen:
            continue
        seen.add(hit['document_id'])
        seed = read_best_candidate(query, {'base': ('L1', hit)}, target)
        document = get_document(target, hit['document_id'])
        body = document.get('body') or ''
        pages = document_pages(document)
        scopes = [(page['body'], page['page_number']) for page in pages if page['body']] if pages else [(body, None)]
        for scope, page in scopes:
            base = next((row for row in rows if row['document_id'] == hit['document_id']
                         and row.get('page_number') == page), None)
            if base is None:
                raise ValueError('section_source_unavailable')
            from retrieval.search import make_hit
            document['status_revision'] = hit.get('status_revision', 0)
            base_hit = make_hit(base, document, hit.get('score', 0), target)
            offset = 0
            while offset < len(scope):
                end = min(len(scope), offset + 3500)
                if end < len(scope):
                    boundary = scope.rfind('\n', offset + 2200, end)
                    if boundary > offset:
                        end = boundary + 1
                excerpt = scope[offset:end]
                key = 'L' + str(len(reads) + 1)
                read = dict(seed, citation_key=key, excerpt=excerpt,
                            excerpt_sha256=body_sha256(excerpt), _base_hit=base_hit,
                            strategy='whole_document' if len(scopes) == 1 and end == len(scope) and offset == 0 else 'full_document_segment',
                            locator=(f'第{page}页；' if page else '') +
                                    ('全文' if offset == 0 and end == len(scope) else f'完整阅读片段：字符{offset + 1}—{end}'),
                            complete=True, required_items=[], offset=offset, end=end,
                            parent_characters=len(body), page_number=page)
                if needs_complete_read(query):
                    read['required_items'] = _best_group(numbered_list_groups(excerpt), query, document['title'])
                validate_read(read, target)
                reads[key] = read
                offset = end
    return reads


def validate_read(read: dict, target) -> None:
    """Revalidate the original retrieved chunk and the expanded source snapshot."""
    from retrieval.search import validate_evidence
    from persistence.storage import get_document
    from integrations.local_model import evidence_allowed
    from integrations.llm_client import ModelError

    base_hit = read.get('_base_hit')
    if not isinstance(base_hit, dict):
        raise ModelError('sources_changed')
    try:
        validate_evidence({'hits': [base_hit]}, target)
        document = get_document(target, read.get('document_id'))
    except Exception:
        raise ModelError('sources_changed') from None
    if document:
        document['status_revision'] = base_hit.get('status_revision', 0)
    if (not document or not evidence_allowed(target, document)
            or not validate_snapshot(read, document)):
        raise ModelError('sources_changed')
    try:
        from persistence.asset_store import validate_child
        validate_child(target, read['document_id'])
    except ValueError:
        raise ModelError('sources_changed') from None
    if read.get('page_number') is not None:
        from documents.pdf_documents import document_pages
        page = next((p for p in document_pages(document) or [] if p['page_number'] == read['page_number']), None)
        if not page or read['excerpt'] not in page['body'] or base_hit.get('page_number') != read['page_number']:
            raise ModelError('sources_changed')
    from persistence.portal_store import get_notice
    notice = get_notice(target, read['document_id'])
    if read.get('portal_fingerprint') is not None:
        from persistence.portal_store import legacy_content_fingerprint, previous_content_fingerprint
        legacy_fingerprint = legacy_content_fingerprint(
            notice['title'], notice['body'], notice['normalized_url'], notice.get('department'),
            notice['category'],
            notice.get('first_published_at').isoformat() if notice.get('first_published_at') else None,
            notice.get('latest_published_at').isoformat() if notice.get('latest_published_at') else None,
            list_published_at=notice.get('list_published_at').isoformat() if notice.get('list_published_at') else None,
            first_published_at_raw=notice.get('first_published_at_raw'),
            latest_published_at_raw=notice.get('latest_published_at_raw')) if notice else None
        previous_fingerprint = previous_content_fingerprint(notice['title'], notice['body'],
            notice['normalized_url'], notice.get('department'), notice['category']) if notice else None
        if (not notice or notice.get('revision') != read.get('portal_revision')
                or _portal_fingerprint(notice) != read.get('portal_fingerprint')
                or notice.get('content_fingerprint') not in {read.get('portal_fingerprint'), legacy_fingerprint, previous_fingerprint}
                or notice.get('body') != document.get('body')):
            raise ModelError('sources_changed')
