"""Stable paragraph/character anchoring and zero-cost classification for notice media."""
from __future__ import annotations

import json
import re


_METADATA_LINE = re.compile(
    r'^(?:首次发布时间|最新发布时间|发布时间|发布日期|发布部门|发布单位|发布机构|来源|阅读人数|阅读次数|浏览人数|浏览次数|访问次数)\s*[:：]?.*$'
)
_TEXT_IMAGE_CUE = re.compile(
    r'详见(?:下|附|配)?图|见下图|请看(?:下)?图|海报如下|具体安排见图|日程见图|扫描.*二维码|扫码|如下图所示'
)


def document_paragraphs(body: str) -> list[dict]:
    """Return 1-based non-empty blank-line paragraphs with exact char offsets in body."""
    from retrieval.search import _part_spans

    text = body or ''
    return [
        {'index': number, 'start': start, 'end': end, 'text': part}
        for number, start, end, part in _part_spans(text)
    ]


def document_segments(body: str, *, title: str = '') -> list[dict]:
    """Return retrieval segments aligned to original paragraph indices and char offsets."""
    from retrieval.search import _part_spans, paragraphs as iter_paragraphs

    text = body or ''
    from ingestion.notice_cleaning import clean_notice
    cleaning = clean_notice(text, title)
    parts = {number: (start, end) for number, start, end, _ in _part_spans(text)}
    cursor_by_range: dict[tuple[int, int], int] = {}
    segments: list[dict] = []
    for seg_text, locator, context, terms in iter_paragraphs(text, cleaning=cleaning):
        if not terms:
            continue
        match = re.search(r'正文第(\d+)段(?:至第(\d+)段)?', locator)
        if match and int(match[1]) in parts:
            p_start = int(match[1])
            p_end = int(match[2] or match[1])
            char_start = parts[p_start][0]
            char_end = parts.get(p_end, (char_start, len(text)))[1]
        else:
            p_start, p_end = None, None
            char_start, char_end = 0, len(text)
        key = (char_start, char_end)
        pos = text.find(seg_text, cursor_by_range.get(key, char_start), char_end)
        if pos >= 0:
            seg_start = pos
            seg_end = pos + len(seg_text)
            cursor_by_range[key] = seg_end
        else:
            seg_start, seg_end = char_start, char_end
        segments.append({
            'segment_index': len(segments),
            'locator': locator,
            'context': context,
            'paragraph_start': p_start,
            'paragraph_end': p_end,
            'char_start': seg_start,
            'char_end': seg_end,
            'text': seg_text,
        })
    return segments


def _compact_index_map(body: str) -> tuple[str, list[int]]:
    chars: list[str] = []
    positions: list[int] = []
    for idx, ch in enumerate(body):
        if not ch.isspace():
            chars.append(ch)
            positions.append(idx)
    return ''.join(chars), positions


def _find_compact_suffix(compact_body: str, text: str) -> tuple[int, int] | None:
    compact = re.sub(r'\s+', '', str(text or ''))
    if len(compact) < 4:
        return None
    for length in (100, 60, 32, 16, 8, len(compact)):
        probe = compact[-min(length, len(compact)):]
        if len(probe) < 4:
            continue
        idx = compact_body.find(probe)
        if idx >= 0:
            return idx, idx + len(probe)
    return None


def _find_compact_prefix(compact_body: str, text: str, start_at: int = 0) -> tuple[int, int] | None:
    compact = re.sub(r'\s+', '', str(text or ''))
    if len(compact) < 4:
        return None
    for length in (100, 60, 32, 16, 8, len(compact)):
        probe = compact[:min(length, len(compact))]
        if len(probe) < 4:
            continue
        idx = compact_body.find(probe, max(0, start_at))
        if idx >= 0:
            return idx, idx + len(probe)
    return None


def resolve_dom_anchor(body: str, dom_anchor: dict | None = None) -> dict:
    """Align DOM prev/next text anchors to stable original paragraph and char offsets."""
    text = body or ''
    raw = dom_anchor if isinstance(dom_anchor, dict) else {}
    prev_excerpt = str(raw.get('prev_text') or '')[:160]
    next_excerpt = str(raw.get('next_text') or '')[:160]
    alt_text = str(raw.get('alt') or '')[:200]
    caption_text = str(raw.get('caption') or '')[:200]

    paragraphs = document_paragraphs(text)
    compact_body, positions = _compact_index_map(text)

    prev_compact = _find_compact_suffix(compact_body, prev_excerpt)
    next_search_from = max(0, prev_compact[1] - 4) if prev_compact else 0
    next_compact = _find_compact_prefix(compact_body, next_excerpt, start_at=next_search_from)

    char_offset: int | None = None
    if prev_compact and positions:
        char_offset = positions[prev_compact[1] - 1] + 1
    elif next_compact and positions:
        char_offset = positions[next_compact[0]]
    elif paragraphs:
        char_offset = paragraphs[0]['end']

    prev_para: int | None = None
    next_para: int | None = None
    if char_offset is not None and paragraphs:
        for para in paragraphs:
            if para['start'] <= char_offset <= para['end'] or para['end'] <= char_offset:
                prev_para = para['index']
            elif para['start'] >= char_offset and next_para is None:
                next_para = para['index']
        if prev_para is None and paragraphs:
            next_para = paragraphs[0]['index']
        elif next_para is None:
            for para in paragraphs:
                if para['index'] > prev_para:
                    next_para = para['index']
                    break

    bound_anchors: list[dict] = []
    target_para_idx = prev_para if prev_para is not None else next_para
    if target_para_idx is not None:
        target_para = next((p for p in paragraphs if p['index'] == target_para_idx), None)
        if target_para:
            bound_anchors.append({
                'paragraph_start': target_para['index'],
                'paragraph_end': target_para['index'],
                'char_start': target_para['start'],
                'char_end': target_para['end'],
            })

    return {
        'version': 1,
        'prev_excerpt': prev_excerpt,
        'next_excerpt': next_excerpt,
        'alt_text': alt_text,
        'caption_text': caption_text,
        'char_offset': char_offset,
        'prev_paragraph_index': prev_para,
        'next_paragraph_index': next_para,
        'bound_anchors': bound_anchors,
        'manual_override': False,
    }


def segments_to_anchors(segments: list[dict], selected_indices: list[int]) -> list[dict]:
    """Convert UI-selected segment indices into stable original-text anchor ranges."""
    by_idx = {seg['segment_index']: seg for seg in segments}
    anchors: list[dict] = []
    seen: set[tuple] = set()
    for idx in selected_indices:
        seg = by_idx.get(idx)
        if not seg:
            continue
        item = {
            'paragraph_start': seg.get('paragraph_start'),
            'paragraph_end': seg.get('paragraph_end'),
            'char_start': seg.get('char_start'),
            'char_end': seg.get('char_end'),
        }
        key = (item['paragraph_start'], item['paragraph_end'], item['char_start'], item['char_end'])
        if key not in seen:
            seen.add(key)
            anchors.append(item)
    return anchors


def anchors_to_segment_indices(segments: list[dict], anchor: dict) -> list[int]:
    """Resolve stored anchor ranges back onto the current segment list."""
    if not segments:
        return []
    bound = anchor.get('bound_anchors') or []
    if anchor.get('manual_override') or bound:
        matched = []
        for seg in segments:
            for item in bound:
                c0, c1 = item.get('char_start'), item.get('char_end')
                p0, p1 = item.get('paragraph_start'), item.get('paragraph_end')
                char_overlap = (
                    c0 is not None and c1 is not None
                    and seg.get('char_start') is not None and seg.get('char_end') is not None
                    and c0 < seg['char_end'] and c1 > seg['char_start']
                )
                para_overlap = (
                    p0 is not None and p1 is not None
                    and seg.get('paragraph_start') is not None and seg.get('paragraph_end') is not None
                    and p0 <= seg['paragraph_end'] and p1 >= seg['paragraph_start']
                )
                if char_overlap or para_overlap:
                    matched.append(seg['segment_index'])
                    break
        return matched
    prev_p = anchor.get('prev_paragraph_index')
    next_p = anchor.get('next_paragraph_index')
    c_off = anchor.get('char_offset')
    matched = []
    for seg in segments:
        p0, p1 = seg.get('paragraph_start'), seg.get('paragraph_end')
        s0, s1 = seg.get('char_start'), seg.get('char_end')
        if c_off is not None and s0 is not None and s1 is not None and s0 <= c_off <= s1:
            matched.append(seg['segment_index'])
        elif prev_p is not None and p0 is not None and p1 is not None and p0 <= prev_p <= p1:
            matched.append(seg['segment_index'])
        elif prev_p is None and next_p is not None and p0 is not None and p1 is not None and p0 <= next_p <= p1:
            matched.append(seg['segment_index'])
    return matched


def _resolve_span_range(body: str, *, char_start: int | None, char_end: int | None, locator: str, excerpt: str):
    p_start = p_end = None
    match = re.search(r'正文第(\d+)段(?:至第(\d+)段)?', locator or '')
    if match:
        p_start = int(match[1])
        p_end = int(match[2] or match[1])
    if char_start is not None and char_end is not None:
        return char_start, char_end, p_start, p_end
    if excerpt and body:
        pos = body.find(excerpt)
        if pos >= 0:
            return pos, pos + len(excerpt), p_start, p_end
    if p_start is not None:
        paragraphs = document_paragraphs(body)
        by_idx = {p['index']: p for p in paragraphs}
        if p_start in by_idx:
            s0 = by_idx[p_start]['start']
            s1 = by_idx.get(p_end, by_idx[p_start])['end']
            return s0, s1, p_start, p_end
    return None, None, p_start, p_end


def match_media_to_span(
    media_rows: list[dict],
    body: str,
    *,
    char_start: int | None = None,
    char_end: int | None = None,
    locator: str = '',
    excerpt: str = '',
) -> list[dict]:
    """Match active article_media rows to a retrieved text span (with boundary compatibility)."""
    span_start, span_end, p_start, p_end = _resolve_span_range(
        body or '', char_start=char_start, char_end=char_end, locator=locator, excerpt=excerpt
    )
    matched: list[dict] = []
    for row in media_rows:
        if row.get('status') == 'deleted' or row.get('review_status') == 'deleted':
            continue
        raw_anchor = row.get('anchor_json')
        anchor = json.loads(raw_anchor) if isinstance(raw_anchor, str) and raw_anchor else (
            raw_anchor if isinstance(raw_anchor, dict) else {}
        )
        if anchor.get('manual_override'):
            hit = False
            for item in anchor.get('bound_anchors') or []:
                c0, c1 = item.get('char_start'), item.get('char_end')
                b0, b1 = item.get('paragraph_start'), item.get('paragraph_end')
                if (span_start is not None and span_end is not None
                        and c0 is not None and c1 is not None and c0 < span_end and c1 > span_start):
                    hit = True
                    break
                if (p_start is not None and p_end is not None
                        and b0 is not None and b1 is not None and b0 <= p_end and b1 >= p_start):
                    hit = True
                    break
            if hit:
                matched.append(row)
            continue

        c_off = anchor.get('char_offset')
        prev_p = anchor.get('prev_paragraph_index')
        next_p = anchor.get('next_paragraph_index')
        hit = False
        if span_start is not None and span_end is not None and c_off is not None and span_start <= c_off <= span_end:
            hit = True
        elif p_start is not None and p_end is not None:
            if prev_p is not None and p_start <= prev_p <= p_end:
                hit = True
            elif prev_p is None and next_p is not None and p_start <= next_p <= p_end:
                hit = True
            elif prev_p is not None and next_p is not None and prev_p == p_start - 1 and next_p == p_start:
                # Boundary compatibility: include an image sitting directly between adjacent chunks.
                hit = True
        if hit:
            matched.append(row)
    return matched


def classify_suspected_text_image(body: str, *, width: int, height: int, media_count: int = 1) -> bool:
    """Zero-cost heuristic routing between display media and suspected text posters."""
    lines = [
        line.strip()
        for line in (body or '').splitlines()
        if line.strip() and not _METADATA_LINE.match(line.strip())
    ]
    substantive = re.sub(r'\s+', '', ''.join(lines))
    char_count = len(substantive)
    cue = bool(_TEXT_IMAGE_CUE.search(body or ''))

    w = max(1, int(width or 1))
    h = max(1, int(height or 1))
    if w >= 400 and h >= 900 and (h / w) >= 1.75:
        return True
    if (char_count < 120 or cue) and w >= 400 and h >= 400:
        return True
    if char_count < 260 and media_count <= 2 and (w * h) >= 450_000:
        return True
    return False
