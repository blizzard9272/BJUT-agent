"""Deterministic post-capture notice cleaning; original bodies remain immutable."""
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

VERSION = 'notice-cleaning-v2'
_LABELS = {
    '首次发布时间': 'first_published_at', '首次发布': 'first_published_at',
    '最新发布时间': 'latest_published_at', '最新发布': 'latest_published_at',
    '发布时间': 'published_at', '发布日期': 'published_at',
    '发布部门': 'publishing_department', '发布单位': 'publishing_department',
    '发布机构': 'publishing_department',
    '阅读人数': 'read_count', '阅读次数': 'read_count', '阅读量': 'read_count',
    '浏览人数': 'read_count', '浏览次数': 'read_count', '浏览量': 'read_count',
    '访问次数': 'read_count', '点击次数': 'read_count',
    '标题': 'title', '落款单位': 'signing_unit', '落款日期': 'signed_at',
}
_FIELD = re.compile(r'(?P<label>' + '|'.join(sorted(_LABELS, key=len, reverse=True)) + r')\s*[:：]\s*')
_DATE = re.compile(r'(\d{4})\s*[-年/.]\s*(\d{1,2})\s*[-月/.]\s*(\d{1,2})\s*日?(?:\s+(\d{1,2}:\d{2}(?::\d{2})?))?')
_UNIT = re.compile(r'[\u4e00-\u9fffA-Za-z0-9·（）()、与及\s]{2,70}(?:学院|学部|大学|办公室|委员会|工作组|研究院|中心|部门|团委|工会|处|部|院)')
_ROLE = r'(?:文字|图片|摄影|摄像|拍照|制作|供稿|撰稿|编辑人|编辑|责任编辑|审核人|审核|审稿|审校|终审)'
_CREDIT_LABEL = _ROLE + r'(?:\s*(?:[、/与及]\s*|\s+)' + _ROLE + r')*\s*[:：]'
_CREDITS = re.compile(r'^[（(【\[]?\s*' + _CREDIT_LABEL)
_NAV = re.compile(r'^(?:上一篇|下一篇|上一条|下一条)\s*[:：]')


def _date_value(value):
    match = _DATE.fullmatch(value.strip())
    if not match:
        return None
    try:
        day = date(*map(int, match.groups()[:3])).isoformat()
        clock = match[4]
        if clock:
            h, m, *s = map(int, clock.split(':'))
            if h > 23 or m > 59 or (s and s[0] > 59):
                return None
        return day + (' ' + clock if clock else '')
    except ValueError:
        return None


@dataclass
class CleanNotice:
    body: str
    title: str
    metadata: dict
    excluded: list[dict]

    @property
    def clean_body(self):
        pieces, cursor = [], 0
        for item in self.excluded:
            pieces.append(self.body[cursor:item['start']])
            cursor = item['end']
        pieces.append(self.body[cursor:])
        return re.sub(r'\n[ \t]*\n(?:[ \t]*\n)+', '\n\n', ''.join(pieces)).strip()

    def spans(self):
        """Kept contiguous slices, numbered against ORIGINAL blank-line paragraphs."""
        from retrieval.search import _part_spans
        for number, start, end, _ in _part_spans(self.body):
            cursor = start
            for item in self.excluded:
                if item['end'] <= cursor or item['start'] >= end:
                    continue
                if item['start'] > cursor:
                    yield from self._trim(number, cursor, item['start'])
                cursor = max(cursor, item['end'])
            if cursor < end:
                yield from self._trim(number, cursor, end)

    def _trim(self, number, start, end):
        raw = self.body[start:end]
        text = raw.strip()
        if text:
            start += len(raw) - len(raw.lstrip())
            yield number, start, start + len(text), text

    def can_join(self, start, end):
        return not any(item['start'] < end and item['end'] > start for item in self.excluded)

    def as_dict(self):
        return {'version': VERSION, 'source_body_sha256': sha256(self.body.encode()).hexdigest(),
                'metadata': dict(self.metadata), 'clean_body': self.clean_body,
                'excluded_spans': list(self.excluded),
                'retained_spans': [{'paragraph': n, 'start': a, 'end': b} for n, a, b, _ in self.spans()]}


def clean_notice(body, title=''):
    """Extract article chrome conservatively, never infer dates from business prose."""
    body = str(body or '')
    lines, offset = [], 0
    for raw in body.splitlines(keepends=True):
        if raw.strip():
            lines.append((offset, offset + len(raw), raw.strip()))
        offset += len(raw)
    metadata = {'title': title} if title else {}
    excluded = {}

    def remove(index, kind):
        start, end, _ = lines[index]
        excluded[index] = {'start': start, 'end': end, 'kind': kind}

    # Only the leading template block can declare publication metadata. Once
    # substantive prose starts, similarly worded body conditions are untouched.
    header_open = True
    for i, (start, end, text) in enumerate(lines):
        if i >= 24:
            break
        if title and re.sub(r'\s+', '', text.lstrip('#').strip()) == re.sub(r'\s+', '', title):
            remove(i, 'metadata:title')
            continue
        if not header_open:
            continue
        # A lecture registration identifier is business evidence, but does not
        # end the surrounding portal header (the read counter follows it).
        if re.fullmatch(r'会议备案编号\s*[:：]\s*[A-Za-z0-9-]+', text):
            continue
        fields = list(_FIELD.finditer(text))
        extracted = {}
        if fields and fields[0].start() == 0:
            for j, field in enumerate(fields):
                value = text[field.end():fields[j + 1].start() if j + 1 < len(fields) else len(text)].strip(' \t|｜;；')
                key = _LABELS[field['label']]
                if key.endswith('_at'):
                    value = _date_value(value)
                elif key == 'read_count':
                    value = int(re.sub(r'[,，]', '', value.rstrip('人次').strip())) if re.fullmatch(r'[\d,，]+\s*[人次]?', value) else None
                elif key in {'publishing_department', 'signing_unit'}:
                    value = value if len(value) <= 80 and not re.search(r'[。！？；;：:]', value) else None
                elif key == 'title':
                    value = value if value == title else None
                if value is None or value == '':
                    extracted = {}
                    break
                extracted[key] = value
        if extracted:
            metadata.update(extracted)
            remove(i, 'metadata:header')
        else:
            header_open = False

    # Footer roles/navigation are removed only in the trailing region; words
    # such as "审核：提交材料后进行资格审核" inside an article remain prose.
    for i, (_, _, text) in enumerate(lines):
        if i in excluded:
            continue
        trailing = i >= max(0, len(lines) - 24)
        if trailing and _NAV.match(text):
            for nav_i in range(i, len(lines)):
                remove(nav_i, 'discard:navigation')
            break
        elif trailing and len(text) <= 200 and _CREDITS.match(text):
            values = re.split(_CREDIT_LABEL, text)
            if len(values) > 1 and all(not re.search(r'[。！？；;]|提交|申请|材料|工作日|办理|条件|通过|负责|流程|须|需', value.strip(' \t；;，,（）()【】[]')) for value in values[1:]):
                remove(i, 'discard:credits')

    active = [i for i in range(len(lines)) if i not in excluded]
    for pos in range(len(active) - 1, 0, -1):
        date_i, unit_i = active[pos], active[pos - 1]
        if date_i < max(0, len(lines) - 24):
            break
        signed = _date_value(lines[date_i][2])
        unit = lines[unit_i][2]
        # A signature can precede an attachment list. Never delete that list.
        after = [lines[i][2] for i in active[pos + 1:]]
        attachments_only = (bool(after) and after[0].startswith('附件')
                            and all(len(text) <= 220 and not re.search(r'[。！？]', text) for text in after))
        if (signed and _UNIT.fullmatch(unit) and pos >= 2
                and (pos == len(active) - 1 or attachments_only)):
            metadata.update(signing_unit=unit, signed_at=signed)
            remove(unit_i, 'metadata:signing_unit')
            remove(date_i, 'metadata:signed_at')
            break
    return CleanNotice(body, title, metadata, sorted(excluded.values(), key=lambda item: item['start']))


def for_document(document):
    if document.get('source_kind') != 'web':
        return CleanNotice(document.get('body') or '', document.get('title') or '', {}, [])
    result = clean_notice(document.get('body'), document.get('title') or '')
    for key in ('url', 'published_at', 'collected_at'):
        if document.get(key) is not None:
            result.metadata.setdefault(key, str(document[key]))
    return result


def metadata_evidence_spans(document):
    """Exact original ranges for metadata evidence, outside the vector input.

    Only selected parent documents enter reading. Do not manufacture prose from
    normalized fields: citations must refer to the original publication line.
    """
    if document.get('source_kind') != 'web':
        return []
    result = for_document(document)
    spans = []
    for item in result.excluded:
        text = result.body[item['start']:item['end']]
        if (item['kind'] in {'metadata:signing_unit', 'metadata:signed_at'}
                or item['kind'] == 'metadata:header'
                and any(label in text for label, key in _LABELS.items()
                        if key in {'first_published_at', 'latest_published_at', 'published_at',
                                   'publishing_department', 'signing_unit', 'signed_at'})):
            start, end = item['start'], item['end']
            end = start + len(text.rstrip())
            if spans and not result.body[spans[-1][1]:start].strip():
                spans[-1] = (spans[-1][0], end)
            else:
                spans.append((start, end))
    return spans


def save_projection(target, document, result):
    """Materialize a versioned derived snapshot, separate from immutable originals."""
    from retrieval.index_maintenance import directory
    path = directory(target) / 'cleaning' / VERSION
    path.mkdir(parents=True, exist_ok=True)
    identity = sha256((str(document['id']) + '\n' + document['content_fingerprint'] + '\n' +
                       document['title'] + '\n' + result.body).encode()).hexdigest()
    destination = path / (identity + '.private.json')
    payload = result.as_dict() | {'document_id': document['id'], 'document_fingerprint': document['content_fingerprint']}
    with NamedTemporaryFile(dir=path, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode())
            stream.close()
            temporary.replace(destination)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)
