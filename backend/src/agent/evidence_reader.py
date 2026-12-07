"""Locate ranked chunks in the original source and spend a bounded reading budget."""
from collections import defaultdict
import re

from agent import section_read
from documents.pdf_documents import document_pages
from retrieval.search import _part_spans, make_hit

MAX_DOCUMENTS = 4
MAX_CANDIDATES = 12
MAX_DOCUMENT_CHARS = 3800
MAX_TOTAL_CHARS = 12000
MAX_ADJACENT_CHARS = 1200
_NAVIGATION = re.compile(r'^(?:(?:上一篇|下一篇|上一条|下一条)\s*[:：]|(?:返回列表|关闭窗口|打印本页)\s*$)')
_CONDITION = re.compile(r'^(?:但(?:是)?|除外|除(?:上述|以下)|例外|仅限|其中|注[:：]|适用范围|特别说明)')
_HEADING = re.compile(r'(?m)^[ \t]*(?:#{1,6} |第[^\n]{1,14}[章节]|[一二三四五六七八九十]+[、．.])')
_YEAR = re.compile(r'(?<!\d)(20\d{2})\s*(?:级|届|年度|学年|年(?=\s*(?:硕士|博士|本科|研究生|招生|招聘|入学|入职)))')
_AUDIENCE = re.compile(r'(本科生|硕士(?:研究生|生)|博士(?:研究生|生)|教职工)')


def compatible(query, title):
    requested_years = set(_YEAR.findall(query))
    title_years = set(_YEAR.findall(title))
    if requested_years and title_years and requested_years.isdisjoint(title_years):
        return False
    requested = {s.replace('研究生', '生') for s in _AUDIENCE.findall(query)}
    only = re.search(r'(?:仅限|只面向)\s*' + _AUDIENCE.pattern, title)
    return not (only and requested and only[1].replace('研究生', '生') not in requested)


def _contains_navigation(excerpt):
    return any(_NAVIGATION.match(line.strip()) for line in excerpt.splitlines())


def _scope_chunks(scope, rows):
    parts = {number: (start, end) for number, start, end, _ in _part_spans(scope)}
    positions = {}
    for row in sorted(rows, key=lambda value: value['id']):
        match = re.search(r'正文第(\d+)段(?:至第(\d+)段)?', row['locator'])
        text = row['body']
        if not text:
            continue
        if match and int(match[1]) in parts:
            start = parts[int(match[1])][0]
            end = parts.get(int(match[2] or match[1]), (start, len(scope)))[1]
        else:
            start, end = 0, len(scope)
        key = (start, end)
        offset = scope.find(text, positions.get(key, start), end)
        if offset < 0:
            continue
        positions[key] = offset + len(text)
        length = 0
        for line in text.splitlines(keepends=True):
            if _NAVIGATION.match(line.strip()):
                break
            length += len(line)
        if length:
            yield offset, offset + len(text[:length].rstrip()), row


def _summary_spans(scope):
    if len(scope) <= MAX_DOCUMENT_CHARS and not _contains_navigation(scope):
        return [(0, len(scope))]
    starts = sorted({0, len(scope), *(m.start() for m in _HEADING.finditer(scope))})
    result = []
    for start, end in zip(starts, starts[1:]):
        section = scope[start:end]
        if len(section) <= MAX_DOCUMENT_CHARS and not _contains_navigation(section):
            result.append((start, end))
        else:
            for _, left, right, text in _part_spans(section):
                if _contains_navigation(text):
                    continue
                if right - left <= MAX_DOCUMENT_CHARS:
                    result.append((start + left, start + right))
                    continue
                beginning = 0
                previous_end = 0
                for match in re.finditer(r'[。！？；\n]+|\Z', text):
                    end = match.end()
                    if end - beginning > MAX_DOCUMENT_CHARS and previous_end > beginning:
                        result.append((start + left + beginning, start + left + previous_end))
                        beginning = previous_end
                    previous_end = end
                if previous_end > beginning:
                    result.append((start + left + beginning, start + left + previous_end))
    return result


def _evidence_spans(scope, chunks, anchor, items, adjacent_left, *, media_notes_by_chunk=None):
    from agent.local_retrieval_graph import item_supported
    from agent.answer_pack import _candidate
    scored = []
    for start, end, row in chunks:
        excerpt = scope[start:end]
        notes = (media_notes_by_chunk or {}).get(row['id']) or []
        eval_excerpt = excerpt + ('\n' + '\n'.join(notes) if notes else '')
        # The final answer contract also recognises dates before a subject,
        # separated by commas. Read those supporting spans even when the
        # stricter clause-local retrieval heuristic only marks them partial.
        item_hits = {item for item in items if item_supported(item, eval_excerpt)
                     or _candidate('', item, {'excerpt': excerpt, 'media_notes': notes})[0]}
        scored.append((start, end, row, item_hits))
    if not scored:
        return []
    covered = set()
    result = []
    selected = set()
    for item in [None, *items]:
        if item in covered:
            continue
        candidates = [part for part in scored if item is None or item in part[3]]
        if item is None:
            candidates = [part for part in scored if part[2]['id'] == anchor['id']]
        if not candidates:
            continue
        start, end, row, direct = max(candidates, key=lambda part: (len(part[3]), -part[0]))
        if (start, end) in selected:
            continue
        selected.add((start, end))
        covered.update(direct)
        original_length = end - start
        parts = _part_spans(scope)
        links = {int(value) for value in re.findall(r'(?:表头|清单头|所属上文)第(\d+)段', row['locator'])}
        for number, left, right, text in parts:
            # Reunite an explicitly linked heading or a nearby qualification clause.
            linked = number in links
            neighbor = 0 <= left - end <= 8 and _CONDITION.match(text)
            if not (linked or neighbor) or _contains_navigation(text):
                continue
            if left < end and right > start:
                continue
            merged_start, merged_end = min(start, left), max(end, right)
            extra = merged_end - merged_start - (end - start)
            if 0 < extra <= adjacent_left and not _contains_navigation(scope[merged_start:merged_end]):
                start, end = merged_start, merged_end
                adjacent_left -= extra
            elif linked and 0 < right - left <= adjacent_left:
                result.append((left, right, row, right - left))
                adjacent_left -= right - left
        result.append((start, end, row, end - start - original_length))
    return result


def read_selected(query, target, selected, rows, items, *, summarize=False, focused=False, media_notes_by_chunk=None):
    from agent.local_retrieval_graph import item_supported
    from agent.answer_pack import _candidate
    by_document = defaultdict(list)
    for row in rows:
        by_document[row['document_id']].append(row)
    local, reads = {}, {}
    total = adjacent = 0
    covered = set()
    read_documents = []
    for _, _, score, document, anchor in selected[:MAX_DOCUMENTS]:
        if total >= MAX_TOTAL_CHARS:
            break
        base = make_hit(anchor, document, score, target)
        seed = section_read.read_best_candidate(query, {'base': ('L1', base)}, target)
        pages = document_pages(document)
        scopes = [(page['body'], page['page_number']) for page in pages] if pages else [(document['body'], None)]
        doc_chars = 0
        doc_limit = MAX_TOTAL_CHARS if summarize else MAX_DOCUMENT_CHARS
        for scope, page_number in scopes:
            page_rows = [row for row in by_document[document['id']] if row.get('page_number') == page_number]
            if not page_rows:
                continue
            chunks = list(_scope_chunks(scope, page_rows))
            from ingestion.notice_cleaning import metadata_evidence_spans
            metadata_spans = metadata_evidence_spans(document) if page_number is None else []
            if summarize:
                proposed = [(start, end, page_rows[0], 0) for start, end in _summary_spans(scope)]
            else:
                missing = [item for item in items if item not in covered]
                page_anchor = anchor if anchor in page_rows else {}
                proposed = _evidence_spans(scope, chunks, page_anchor or {'id': None},
                                           missing, MAX_ADJACENT_CHARS - adjacent,
                                           media_notes_by_chunk=media_notes_by_chunk)
                if focused and not proposed and len(scope) <= MAX_DOCUMENT_CHARS and not _contains_navigation(scope):
                    proposed = [(0, len(scope), page_rows[0], 0)]
                # Read citable source metadata for already selected parents;
                # it is neither a standalone retrieval chunk nor vector input.
                proposed = [(a, b, page_rows[0], 0) for a, b in metadata_spans] + proposed
            occupied = []
            for start, end, row, extra in proposed:
                if (len(reads) >= 24 or not scope[start:end].strip() or
                        any(start < b and end > a for a, b in occupied) or
                        end - start > MAX_DOCUMENT_CHARS or doc_chars + end - start > doc_limit or
                        total + end - start > MAX_TOTAL_CHARS or adjacent + extra > MAX_ADJACENT_CHARS):
                    continue
                excerpt = scope[start:end]
                key = 'L' + str(len(reads) + 1)
                hit = make_hit(row, document, score, target)
                prefix = f'物理第{page_number}页；页内字符' if page_number else '正文字符'
                read = dict(seed, citation_key=key, excerpt=excerpt, _base_hit=hit,
                            excerpt_sha256=section_read.body_sha256(excerpt),
                            strategy=('document_metadata' if (start, end) in metadata_spans and not summarize else 'summary_section' if summarize else 'evidence_context'
                                      if extra == end - start else 'ranked_evidence'),
                            locator=f'{prefix}{start + 1}—{end}', complete=True,
                            parent_complete=len(scopes) == 1 and start == 0 and end == len(scope),
                            page_number=page_number, offset=start, end=end, required_items=[],
                            parent_characters=len(document['body']))
                section_read.validate_read(read, target)
                occupied.append((start, end))
                reads[key] = read
                local[key] = (key, hit)
                doc_chars += end - start
                total += end - start
                adjacent += extra
                if not summarize:
                    notes = (media_notes_by_chunk or {}).get(row['id']) or []
                    eval_excerpt = excerpt + ('\n' + '\n'.join(notes) if notes else '')
                    covered.update(item for item in items if item_supported(item, eval_excerpt)
                                   and _candidate('', item, {'excerpt': excerpt, 'media_notes': notes})[0])
        if doc_chars:
            read_documents.append(document['id'])
        if not summarize and items and covered.issuperset(items):
            break
    return local, reads, {'read_documents': read_documents, 'characters': total,
                          'adjacent_characters': adjacent, 'covered_items': sorted(covered)}
