"""Verified SQLite evidence with BM25 and opt-in Bailian semantic retrieval."""
import argparse
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
from threading import RLock

import jieba
from rank_bm25 import BM25Plus

from ingestion.ingestion import DocumentInput
from documents.file_documents import file_fingerprint, read_original, source_metadata
from documents.pdf_documents import document_pages
from persistence.storage import DEFAULT_DB_PATH, connect, init_db
from integrations.embedding_client import EmbeddingClient, EmbeddingError
from retrieval.vector_cache import semantic_scores, sync_index
from security.data_domains import DomainDenied

VERSION = 'paragraph-jieba0421-bm25plus-v7-notice-cleaning'
# Experiment switches, read at call time. Defaults are the shipped behaviour; the
# stage-5 harness flips them to measure each production-only heuristic separately.
HARD_FILTERS = True
COVERAGE_RATIO = 0.5
# Off by default: on the frozen 84-case set the curated synonyms changed 6 production
# outputs and lost one rule hit (stage5/arms.json), so they stay available for a future
# evaluation but are not part of the shipped ranking.
SYNONYMS_ENABLED = False
# Curated Chinese paraphrases for the questions this domain actually receives. Only
# terms already present in the corpus vocabulary are added to scoring, so a synonym
# can never invent evidence or relax the coverage gate.
SYNONYM_MAP = {
    '建校': ('创建', '成立于', '建院', '创办'),
    '创建': ('建校', '成立于', '创办'),
    '咨询电话': ('联系电话', '电话号码', '电话'),
    '联系电话': ('咨询电话', '电话'),
    '电话': ('咨询电话', '联系电话'),
    '开放时间': ('开馆时间', '服务时间', '开放'),
    '服务时间': ('开放时间', '开馆时间'),
    '借书': ('借阅', '外借'),
    '借阅': ('借书', '外借'),
    '册数': ('借书册数',),
    '工作经验': ('工作年限', '从业年限'),
    '工作年限': ('工作经验', '从业年限'),
    '学费': ('收费标准', '收费'),
    '收费': ('收费标准', '学费'),
    '住宿': ('宿舍', '公寓'),
    '报考点': ('报名点', '考点', '报考点代码'),
    '推免': ('推荐免试',),
    '学制': ('修业年限', '学习年限'),
    '初试': ('笔试',),
    '复试': ('面试',),
    '复试线': ('复试分数线', '复试基本分数线'),
}
# Stage-6 controlled relaxation. Only evidence-shape guards may be relaxed, and only
# when the strict pass finds nothing (or the question asks for a checkable attribute);
# identity guards (year, audience, code, scope, 1105, full/part-time) are never relaxed.
RELAX_ON_EMPTY = False
RELAX_ATTRIBUTE = False
RELAXABLE_REASONS = frozenset({'evidence_facet', 'enrollment_time_window', 'part_time'})
ATTRIBUTE_QUERY = re.compile(r'电话|联系电话|咨询|几点|时间|地址|在哪|多少|金额|费用|学费|价格|编号|代码|邮编|邮箱')
STOP = set('的 了 和 与 及 在 是 有 吗 呢 啊 我 你 请 请问 想 了解 什么 哪些 哪里 哪儿 如何 怎么 是否 可以 需要 能 多少 时候 什么时候 这个 那个 学校 北工大 北京工业大学 人 人员 有关 关于 相关 信息 资料 一下 区别 不同'.split())
tokenizer = jieba.Tokenizer()
import tempfile
tokenizer.tmp_dir = tempfile.gettempdir()
tokenizer.cache_file = 'jieba-0.42.1.cache'
jieba.setLogLevel(logging.WARNING)
token_lock = RLock()


class IndexUnavailable(ValueError):
    pass


DIGIT_RUN = re.compile(r'\d+(?:\.\d+)?')
FULLWIDTH_DIGITS = str.maketrans('０１２３４５６７８９', '0123456789')
# One-digit values ("1个", "3年") are common words in Chinese; keeping them as terms
# added noise and cost rank on the frozen set (see stage4/numeric-variants.json),
# so only 2+ digit numbers (years, codes, phone numbers, decimals) are indexed.
MIN_NUMBER_DIGITS = 2


def tokens(text: str) -> list[str]:
    text = text.lower().translate(FULLWIDTH_DIGITS)
    with token_lock:
        result = tokenizer.lcut(text, HMM=False)
    kept = [t for t in result if (len(t) > 1 or (t.isdigit()
                                                  and len(t) >= MIN_NUMBER_DIGITS))
            and re.fullmatch(r'[a-z0-9\u4e00-\u9fff]+', t) and t not in STOP]
    # jieba splits "010-67391819" into fragments and dropped the number itself,
    # so phone numbers, years and codes could not be matched by their digits.
    for number in DIGIT_RUN.findall(text):
        if len(number.replace('.', '')) >= MIN_NUMBER_DIGITS and number not in kept:
            kept.append(number)
    return kept


def init_search_schema(db_path: Path = DEFAULT_DB_PATH) -> None:
    from persistence.postgres_store import is_postgres, assert_schema
    if is_postgres(db_path):
        assert_schema(db_path)
        return
    init_db(db_path)
    with closing(connect(db_path)) as c, c:
        columns = {r['name'] for r in c.execute('PRAGMA table_info(chunks)')}
        for name in ['document_fingerprint', 'tokens_json', 'context']:
            if name not in columns:
                c.execute(f'ALTER TABLE chunks ADD COLUMN {name} TEXT')
        c.execute('''CREATE TABLE IF NOT EXISTS retrieval_state (
            id INTEGER PRIMARY KEY CHECK (id=1), status TEXT NOT NULL,
            version TEXT, manifest TEXT, checksum TEXT, built_at TEXT, error TEXT
        )''')


def source_fingerprint(document: dict, db_path: Path = DEFAULT_DB_PATH) -> str:
    try:
        if document['source_kind'] == 'file':
            read_original(document,db_path)
            fingerprint = file_fingerprint(document)
        else:
            data = DocumentInput.model_validate({k:document[k] for k in ('title','body','url','published_at')})
            fingerprint = data.fingerprint()
    except (ValueError,KeyError,TypeError) as error:
        raise IndexUnavailable('资料内容无效，请核对资料并重建索引。') from error
    if fingerprint != document['content_fingerprint']:
        raise IndexUnavailable('资料正文与内容指纹不一致，请核对资料后重建索引。')
    return fingerprint


MAX_CHUNK_CHARS = 800
SHORT_PARAGRAPH_CHARS = 12
ATTACHMENT_LINE = re.compile(r'附件[：:]?.*\((?:https?://[^)]*)\)', re.I)
# Portal attachment widget ("- 附件【 [xxx.docx](download.jsp…)"): chrome, not prose.
ATTACHMENT_WIDGET = re.compile(r'^[-—–•·*\s]*附件\s*【')
CHAPTER_HEADING = re.compile(r'^第[一二三四五六七八九十百零〇0-9]{1,6}[章节]')
CLAUSE_HEADING = re.compile(r'^(第[一二三四五六七八九十百零〇0-9]{1,6}条)')
SENTENCE_BREAK = re.compile(r'(?<=[。！？；!?;])')
LIST_ITEM = re.compile(r'^\s*(?:\d{1,2}[.、．]|[（(]\s*\d{1,2}\s*[)）]|[①②③④⑤⑥⑦⑧⑨⑩])\s*')
LEAD_IN_END = re.compile(r'[：:]\s*$')
# Structure links attach the table header / list lead-in to a following row or item as
# its context. The link text is a verbatim slice of the same document; the locator says
# where that slice lives, so a reader can trace the chunk back to the original body.
STRUCTURE_LINKS = True


def _table_cells(text: str):
    if '|' not in text:
        return []
    cells = [cell.strip() for cell in text.split('|')]
    return cells if len(cells) >= 2 and all(cells) else []


def _is_table_header(text: str) -> bool:
    cells = _table_cells(text)
    return bool(cells) and not any(re.search(r'\d', cell) for cell in cells) and all(len(c) <= 20 for c in cells)


def _part_spans(body: str):
    """Blank-line parts with exact offsets, so a merged chunk is always a substring."""
    bounds = [0] + [match.end() for match in re.finditer(r'\n\s*\n', body)] + [len(body)]
    spans = []
    for index in range(len(bounds) - 1):
        raw = body[bounds[index]:bounds[index + 1]]
        text = raw.strip()
        if not text:
            continue
        start = bounds[index] + len(raw) - len(raw.lstrip())
        spans.append((index + 1, start, start + len(text), text))
    return spans


def _split_long(text: str, limit: int = MAX_CHUNK_CHARS) -> list[str]:
    """Cut an over-long paragraph on sentence boundaries; hard-cut only a runaway sentence."""
    pieces, current = [], ''
    for sentence in SENTENCE_BREAK.split(text):
        if current and len(current) + len(sentence) > limit:
            pieces.append(current)
            current = sentence
        else:
            current += sentence
    if current:
        pieces.append(current)
    result = []
    for piece in pieces:
        while len(piece) > limit:
            result.append(piece[:limit])
            piece = piece[limit:]
        if piece.strip():
            result.append(piece)
    return result


def paragraphs(body: str, *, allow_latin=False, cleaning=None):
    section, parent, parent_number, clause = '', '', 0, ''
    table_header, table_header_number = '', 0
    list_head, list_head_number = '', 0
    spans = list(cleaning.spans()) if cleaning is not None else _part_spans(body)
    can_join = cleaning.can_join if cleaning is not None else lambda start, end: True
    position = 0
    while position < len(spans):
        number, start, end, paragraph = spans[position]
        position += 1
        if re.match(r'^[一二三四五六七八九十]+、', paragraph) and len(paragraph) < 40:
            section, parent, parent_number = paragraph[:60], '', 0
            table_header, list_head = '', ''
            continue
        if CHAPTER_HEADING.match(paragraph) and len(paragraph) < 40:
            section, parent, parent_number = paragraph[:60], '', 0
            table_header, list_head = '', ''
            continue
        matched = CLAUSE_HEADING.match(paragraph)
        if matched:
            clause = matched[1]
            if (paragraph.strip() == clause and position < len(spans)
                    and can_join(start, spans[position][2])):
                # A bare "第X条" heading belongs with the text that follows it.
                end = spans[position][2]
                paragraph = body[start:end]
                position += 1
        cells = _table_cells(paragraph) if STRUCTURE_LINKS else []
        if cells:
            # A header row opens (or re-opens) a table; data rows keep pointing at it.
            if _is_table_header(paragraph):
                table_header, table_header_number = paragraph, number
        elif STRUCTURE_LINKS and table_header:
            table_header, table_header_number = '', 0
        if re.match(r'^（[一二三四五六七八九十]+）', paragraph):
            parent, parent_number = paragraph, number
        context = parent if parent_number and parent_number != number else ''
        # Keep a condition introduction with its immediately following circled clauses.
        if re.search(r'(?:下列|以下)条件(?:之一)?[：:]$', paragraph):
            while (position < len(spans) and can_join(start, spans[position][2])
                   and re.match(r'^[①②③④⑤⑥⑦⑧⑨⑩]', spans[position][3])):
                end = spans[position][2]
                paragraph = body[start:end]
                position += 1
        if (paragraph.startswith('[原文图片') or ATTACHMENT_LINE.fullmatch(paragraph)
                or ATTACHMENT_WIDGET.match(paragraph)):
            continue
        # Short fragments ("特此通知。", orphan numbering) join the next real paragraph.
        while (position < len(spans) and len(paragraph) < SHORT_PARAGRAPH_CHARS
               and can_join(start, spans[position][2])
               and not cells
               and not re.match(r'^[一二三四五六七八九十]+、', spans[position][3])
               and not spans[position][3].startswith('[原文图片')
               and not ATTACHMENT_LINE.fullmatch(spans[position][3])
               and not ATTACHMENT_WIDGET.match(spans[position][3])):
            end = spans[position][2]
            paragraph = body[start:end]
            position += 1
        if STRUCTURE_LINKS:
            # A short title such as "图书借阅权限表" is merged into the header row above;
            # re-read the merged part so the header is still registered for its data rows.
            cells = _table_cells(paragraph)
            if cells and _is_table_header(paragraph):
                table_header = paragraph.split('\n\n')[-1].strip()
                table_header_number = number
        if not re.search(r'[\u4e00-\u9fff]', paragraph) and not (allow_latin and re.search(r'[a-zA-Z]{2,}', paragraph)):
            continue
        structure_context, structure_label = '', ''
        if STRUCTURE_LINKS and not cells and list_head and LIST_ITEM.match(paragraph):
            # A numbered item separated from its lead-in ("续借方式如下：") can still be
            # read only together with it, so the lead-in becomes the item's context.
            structure_context = f'清单头：{list_head}'
            structure_label = f'；清单头第{list_head_number}段'
        elif STRUCTURE_LINKS and cells and table_header and paragraph != table_header:
            structure_context = f'表头：{table_header}'
            structure_label = f'；表头第{table_header_number}段'
        if structure_context and structure_context.split('：', 1)[-1] in context:
            # The lead-in is already the parent paragraph; do not repeat it.
            structure_context, structure_label = '', ''
        full_context = '；'.join(part for part in (context, structure_context) if part)
        last_number = spans[position - 1][0]
        locator = f'正文第{number}段' + (f'至第{last_number}段' if last_number > number else '')
        if section:
            locator += f'；{section}'
        if clause:
            locator += f'；{clause}'
        locator += structure_label
        if context:
            locator += f'；所属上文第{parent_number}段'
        pieces = _split_long(paragraph)
        previous = ''
        for index, piece in enumerate(pieces, 1):
            piece_locator = locator + (f'（第{index}部分）' if len(pieces) > 1 else '')
            piece_context = full_context
            if index > 1 and previous:
                tail = f'上文：{previous[-60:]}'
                piece_context = f'{full_context}；{tail}' if full_context else tail
            piece_terms = tokens(piece + ' ' + section + ' ' + clause + ' ' + piece_context)
            # Cleaning can isolate a necessary short name previously joined to
            # the signature. Keep it indexable even when jieba emits single chars.
            if (cleaning is not None and not piece_terms
                    and re.fullmatch(r'[\u4e00-\u9fff· ]{2,12}', piece)
                    and len(piece.replace(' ', '')) >= 2):
                piece_terms = [piece.replace(' ', '')]
            yield piece, piece_locator, piece_context, piece_terms
            previous = piece
        if STRUCTURE_LINKS and not cells and LEAD_IN_END.search(paragraph) and len(paragraph) <= 80:
            list_head, list_head_number = paragraph, number
        elif STRUCTURE_LINKS and not cells and len(paragraph) > 120:
            list_head, list_head_number = '', 0


def chunk_checksum(rows) -> str:
    payload = [[r[k] for k in ('id','document_id','body','locator','context','document_fingerprint','tokens_json')] for r in rows]
    # Keep historical web/text checksums; bind every newly populated physical page.
    for item,row in zip(payload,rows):
        if row['page_number'] is not None:item.append(row['page_number'])
    return sha256(json.dumps(payload, ensure_ascii=False, separators=(',',':')).encode('utf-8')).hexdigest()


def eligible_documents(connection, *, metadata_only=False):
    fields = 'id,enabled,content_fingerprint' if metadata_only else '*'
    documents = {row['id']: dict(row) for row in connection.execute(
        f'SELECT {fields} FROM documents WHERE enabled=1 ORDER BY id')}
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    revisions = dict(connection.execute('SELECT document_id,revision FROM document_status_state')) if 'document_status_state' in tables else {}
    for document in documents.values():
        document['status_revision'] = revisions.get(document['id'], 0)
    if {'p33_assets', 'p33_asset_versions'} <= tables:
        versions = connection.execute('''SELECT v.child_document_id,v.id,v.status,v.parent_fingerprint,
            v.parent_status_revision,a.current_version,a.parent_document_id,
            a.parent_fingerprint AS asset_parent_fingerprint
            FROM p33_asset_versions v JOIN p33_assets a ON a.id=v.asset_id
            WHERE v.child_document_id IS NOT NULL''').fetchall()
        for row in versions:
            parent = documents.get(row['parent_document_id'])
            if (row['id'] != row['current_version'] or row['status'] not in {'ready', 'partial'}
                    or not parent or parent['content_fingerprint'] != row['parent_fingerprint']
                    or parent['content_fingerprint'] != row['asset_parent_fingerprint']
                    or parent['status_revision'] != row['parent_status_revision']):
                documents.pop(row['child_document_id'], None)
    return documents


def build_index(db_path: Path = DEFAULT_DB_PATH, *, embedding_client=None) -> dict:
    from retrieval.index_maintenance import maintenance_lock, write_status
    from retrieval.evidence_retrieval import configuration
    with maintenance_lock(db_path):
        if configuration(db_path):
            write_status(db_path, status='building', phase='bm25')
        try:
            return _build_index(db_path, embedding_client=embedding_client)
        except Exception:
            if configuration(db_path):
                write_status(db_path, status='degraded', reason='bm25_index_failed')
            raise


def _build_index(db_path: Path = DEFAULT_DB_PATH, *, embedding_client=None) -> dict:
    init_search_schema(db_path)
    with closing(connect(db_path)) as c:
        try:
            with c:
                c.execute("INSERT INTO retrieval_state(id,status) VALUES(1,'building') ON CONFLICT(id) DO UPDATE SET status='building',error=NULL")
            # Rows and ready state commit together; failure retains old chunks but blocks use.
            with c:
                c.execute('BEGIN IMMEDIATE')
                documents = list(eligible_documents(c).values())
                chunk_fields=('document_id','body','locator','context','document_fingerprint','tokens_json','page_number')
                existing={}
                old_rows=c.execute('SELECT * FROM chunks ORDER BY id').fetchall()
                for old in old_rows:existing.setdefault(tuple(old[k] for k in chunk_fields),[]).append(old['id'])
                next_chunk_id=max((row['id'] for row in old_rows),default=0)+1
                manifest, prepared = {}, []
                for document in documents:
                    fingerprint = source_fingerprint(document,db_path)
                    manifest[str(document['id'])] = fingerprint
                    pages = document_pages(document)
                    units = pages if pages is not None else [{'body':document['body'],'page_number':None}]
                    from ingestion.notice_cleaning import for_document, save_projection
                    cleaning = for_document(document) if document['source_kind'] == 'web' else None
                    if cleaning is not None:save_projection(db_path, document, cleaning)
                    for unit in units:
                        for body, locator, context, terms in paragraphs(unit['body'],allow_latin=document['source_kind']=='file',cleaning=cleaning):
                            if terms:
                                number=unit['page_number']
                                if number is not None:locator=f'第{number}页；'+locator
                                prepared.append((document['id'],body,locator,context,fingerprint,json.dumps(terms,ensure_ascii=False),number))
                numbered=[]
                for values in prepared:
                    retained=existing.get(tuple(values))
                    if retained:ident=retained.pop(0)
                    else:ident=next_chunk_id;next_chunk_id+=1
                    numbered.append((ident,*values))
                c.execute('DELETE FROM chunks')
                c.executemany('INSERT INTO chunks(id,document_id,body,locator,context,document_fingerprint,tokens_json,page_number) VALUES(?,?,?,?,?,?,?,?)', numbered)
                if getattr(c,'dialect',None)=='postgresql':
                    c.execute("SELECT setval(pg_get_serial_sequence('chunks','id'),COALESCE((SELECT max(id) FROM chunks),1),EXISTS(SELECT 1 FROM chunks))")
                rows = c.execute('SELECT * FROM chunks ORDER BY id').fetchall()
                built_at = datetime.now(timezone.utc).isoformat()
                c.execute("UPDATE retrieval_state SET status='ready',version=?,manifest=?,checksum=?,built_at=?,error=NULL WHERE id=1",
                          (VERSION,json.dumps(manifest,sort_keys=True),chunk_checksum(rows),built_at))
            result = {'documents':len(documents),'chunks':len(prepared),'built_at':built_at,'status':'ready'}
        except Exception as error:
            c.rollback()
            with c:
                c.execute("UPDATE retrieval_state SET status='failed',error=? WHERE id=1", (type(error).__name__,))
            raise IndexUnavailable('索引重建失败，检索已暂停。请核对资料或存储后重新执行准备命令。') from error
    # BM25 commits first. A provider failure cannot mark valid local evidence failed.
    result['embedding'] = prepare_embeddings(db_path, embedding_client)
    return result


def prepare_embeddings(db_path: Path = DEFAULT_DB_PATH, client=None) -> dict:
    from retrieval.evidence_retrieval import configuration, prepare_index
    if configuration(db_path):
        try:
            return prepare_index(db_path)
        except Exception as error:
            reason = str(error) if re.fullmatch(r'dense_[a-z_]+', str(error)) else 'dense_update_failed'
            return {'status': 'degraded', 'reason': reason}
    state, documents, rows, _ = load_snapshot(db_path)
    try:
        return sync_index(db_path,rows,documents,state['checksum'],client)
    except (EmbeddingError,sqlite3.Error,OSError,DomainDenied) as error:
        return {'status':'degraded','reason':getattr(error,'code','embedding_storage_unavailable')}


def admission_year(title: str) -> int | None:
    match = re.search(r'(20\d{2})年?(?:全国)?(?:硕士|研究生|研考)', title)
    return int(match[1]) if match else None


def no_results(query: str, built_at: str, message: str = '当前资料中未找到足够相关的依据，请调整关键词或明确年度和对象。') -> dict:
    return {'kind':'retrieval','status':'no_results','query':query,'message':message,'indexed_at':built_at,'hits':[]}


def normalize_query(query: str) -> str:
    """Only known conversational wrappers/time synonyms; never drop arbitrary OOV terms."""
    query = re.sub(r'^(?:你好[，,！!\s]*|您好[，,！!\s]*|请问|麻烦问一下|我想知道|我想了解|想了解)+', '', query.strip())
    query = query.replace('具体什么时候报名', '报名时间').replace('什么时候报名', '报名时间')
    query = query.replace('报名时间是几点到几点', '报名时间')
    query = query.replace('硕士研究生', '硕士')
    query = re.sub(r'黑龙江(?!省)', '黑龙江省', query)
    query = re.sub(r'(?:是什么|有哪些|什么要求)[呢吗]?[？?。\s]*$', lambda m: '要求' if m[0].startswith('什么要求') else '', query)
    return query


def _load_snapshot(db_path, *, validate_documents=True, include_corpus=True, validate_scope=False):
    """Shared local validity check; revalidation never embeds or re-ranks a question."""
    try:
        with closing(connect(db_path)) as c:
            c.execute('BEGIN')
            state = c.execute('SELECT * FROM retrieval_state WHERE id=1').fetchone()
            if state is None or state['status'] != 'ready' or state['version'] != VERSION:
                raise IndexUnavailable('检索索引未就绪或上次重建失败，请先执行索引准备命令。')
            manifest = json.loads(state['manifest'])
            documents = eligible_documents(c)
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            revisions = dict(c.execute('SELECT document_id,revision FROM document_status_state')) if 'document_status_state' in tables else {}
            for document in documents.values():
                document['status_revision'] = revisions.get(document['id'], 0)
                if validate_documents and manifest.get(str(document['id'])) != source_fingerprint(document,db_path):
                    raise IndexUnavailable('资料已变化，检索索引需要重建，暂不返回旧片段。')
            all_rows = c.execute('SELECT * FROM chunks ORDER BY id').fetchall()
            if chunk_checksum(all_rows) != state['checksum']:
                raise IndexUnavailable('检索索引完整性检查失败，请重建索引。')
            if validate_scope and set(manifest) != {str(key) for key in documents}:
                raise IndexUnavailable('资料范围已变化，请重建索引。')
            rows = [dict(r) for r in all_rows if r['document_id'] in documents
                    and r['document_fingerprint'] == documents[r['document_id']]['content_fingerprint']]
            corpus = [json.loads(r['tokens_json']) for r in rows] if include_corpus else []
    except (sqlite3.Error, json.JSONDecodeError, TypeError) as error:
        raise IndexUnavailable('无法读取检索索引，请检查本地存储并重建索引。') from error
    return dict(state),documents,rows,corpus


def load_snapshot(db_path, *, validate_scope=False):
    return _load_snapshot(db_path, validate_scope=validate_scope)


_history_evidence = ContextVar('history_evidence', default=None)


@contextmanager
def evidence_validation_scope():
    """Share checks inside one synchronous local phase, never across model waits.

    A fresh phase reloads index state/checksum and checks the cited originals.
    Sending evidence and validating a returned answer must use separate phases.
    """
    token = _history_evidence.set({})
    try:
        yield
    finally:
        _history_evidence.reset(token)


@contextmanager
def history_evidence_scope():
    """Reuse checks within one history GET; the next GET starts fresh."""
    with evidence_validation_scope():
        yield


def _evidence_snapshot(evidence, db_path):
    cache = _history_evidence.get()
    if cache is None:
        state, documents, rows, _ = load_snapshot(db_path)
        return documents, {r['id']: r for r in rows}
    key = str(Path(db_path).resolve())
    if key not in cache:
        # History needs the cited facts, not a fresh search over every original.
        # Still verify the entire chunk checksum and ready/version state once.
        state, documents, rows, _ = _load_snapshot(
            db_path, validate_documents=False, include_corpus=False)
        cache[key] = (state, documents, {r['id']: r for r in rows}, set())
    state, documents, current, checked = cache[key]
    manifest = json.loads(state['manifest'])
    for hit in evidence['hits']:
        row = current.get(hit['chunk_id'])
        if row is None:
            raise IndexUnavailable('引用片段已失效。')
        did = row['document_id']
        if did not in checked:
            if manifest.get(str(did)) != source_fingerprint(documents[did], db_path):
                raise IndexUnavailable('引用资料已变化，请重新核对。')
            checked.add(did)
    return documents, current


def validate_evidence(evidence, db_path=DEFAULT_DB_PATH):
    documents,current=_evidence_snapshot(evidence,db_path)
    for hit in evidence['hits']:
        row=current.get(hit['chunk_id'])
        if row is None:raise IndexUnavailable('引用片段已失效。')
        document=documents[row['document_id']]
        expected=make_hit(row,document,0,db_path)
        from security.data_domains import stamp
        expected_space=stamp(db_path)
        if expected_space and hit.get('space_id')!=expected_space['space_id']:
            raise IndexUnavailable('引用不属于当前资料域。')
        keys=('chunk_id','document_id','content_fingerprint','status_revision','excerpt','context','locator','title','url','published_at',
              'collected_at','admission_year','source_kind','file_name','download_url','page_number','view_url')
        if any(hit.get(k,0 if k=='status_revision' else None)!=expected.get(k) for k in keys):raise IndexUnavailable('引用资料或定位已变化。')


def make_hit(row,document,score,db_path=None):
    from security.data_domains import stamp
    from ingestion.notice_cleaning import for_document
    return {'chunk_id':row['id'],'document_id':document['id'],'title':document['title'],
            'document_metadata':for_document(document).metadata,
            **(stamp(db_path) if db_path is not None else {}),
            'status_revision':document.get('status_revision',0),
            'url':document['url'],'published_at':document['published_at'],'collected_at':document['collected_at'],
            'admission_year':admission_year(document['title']),'locator':row['locator'],'excerpt':row['body'],'context':row['context'],
            'content_fingerprint':row['document_fingerprint'],'score':round(float(score),6),**source_metadata(document),
            'page_number':row['page_number'],
            'view_url':f'/api/documents/{document["id"]}/pages/{row["page_number"]}' if row['page_number'] is not None else None}


def evidence_facet(query, body):
    """Conservative observable evidence types; similarity alone cannot supply a date/address/fee fact."""
    if re.search(r'地址|校址|在哪[里儿]|坐落',query) and not re.search(r'地址|校址|坐落|[路街园]\d+号',body):return False
    if re.search(r'创办|建校|成立|创建',query) and re.search(r'哪年|哪一年|何时|什么时候|时间|\d{4}',query):
        if not re.search(r'(?:创办|建校|成立|创建).{0,12}(?:19|20)\d{2}|(?:19|20)\d{2}.{0,12}(?:创办|建校|成立|创建)',body):return False
    if re.search(r'费|缴|交钱',query) and not re.search(r'费|缴',body):return False
    if re.search(r'费|缴|交钱',query) and re.search(r'最晚|截止|哪天',query) and not re.search(r'截止|最晚|期限',body):return False
    if re.search(r'每天|每日',query) and re.search(r'几点|时间|开放',query):
        if not re.search(r'每天|每日',body) or not re.search(r'\d{1,2}[：:]\d{2}',body):return False
    if re.search(r'开馆|恢复开放',query) and not re.search(r'开馆|开放',body):return False
    if re.search(r'最晚|截止|几点|起止|啥时候|什么时候|何时|哪天|时间',query):
        if not re.search(r'\d{1,2}月\d{1,2}日|\d{1,2}[：:]\d{2}|(?:19|20)\d{2}年',body):return False
    return True


def flexible_facet(query):
    return bool(re.search(r'地址|校址|在哪[里儿]|创办|建校|成立|创建|费|缴|交钱',query)
                or (re.search(r'报名|网报',query) and re.search(r'时间|何时|什么时候|截止|哪天|起止|啥时候|几点',query)))


def semantic_relevant(query,row,document,similarity,threshold,rare_anchors):
    body=row['body']+' '+row['context']
    # Keep explicit service/topic qualifiers; a shared university/admissions title cannot satisfy them.
    for topic in ('宿舍','空调','电费','食堂','猫咖','火星','图书馆'):
        if topic in query and topic not in body+' '+document['title']:return False
    if not evidence_facet(query,body):return False
    # Require an observable topic anchor or an identifiable evidence facet in the actual excerpt.
    facet=flexible_facet(query)
    anchors=set(tokens(query)) & set(tokens(body))
    exact_subject=bool(rare_anchors.intersection(tokens(body)))
    # Keep hard scope/facet checks, but do not reject a semantically strong result
    # merely because a conversational synonym is absent from the Jieba vocabulary.
    # Exact rare terms still help retrieval; cosine can recover natural paraphrases.
    if rare_anchors and not facet and not exact_subject:return False
    effective=max(0.42,threshold-0.10) if exact_subject or facet else max(0.42,threshold)
    return similarity>=effective and (bool(anchors or facet) or similarity>=min(0.70,threshold+0.12))


def _hard_filter_reason(row, document, query, years, codes, requested_year) -> str | None:
    """Topic/scope guards that reject a chunk before scoring; returns the reason or None."""
    context = row['body'] + ' ' + row['locator'] + ' ' + row['context']
    if any(topic in query and topic not in document['title'] + ' ' + context
           for topic in ('宿舍','空调','电费','食堂','猫咖','火星','图书馆')):
        return 'topic_mismatch'
    if not evidence_facet(query, row['body'] + ' ' + row['context']):
        return 'evidence_facet'
    if requested_year and admission_year(document['title']) != requested_year:
        return 'requested_year'
    if any(year not in document['title'] + context for year in years):
        return 'query_year'
    if ('图书馆' in query and not years and re.search(r'开放|开馆|开放时间|几点|营业', query)
            and re.search(r'20\d{2}', document['title']) and int(re.search(r'20\d{2}', document['title'])[0]) < 2025):
        return 'old_library_notice'  # A dated historic notice is not evidence of current library hours.
    if any(code not in document['title'] + context for code in codes):
        return 'code'
    if any(scope in query and scope not in document['title'] + context
           for scope in ['黑龙江','中国建筑科学研究院','中国航空工业规划设计研究院']):
        return 'scope'
    if '1105' in query and '1105' not in document['title'] + context:
        return '1105'
    if '非全日制' in query and '非全日制' not in context:
        return 'part_time'
    if '全日制' in query and '非全日制' not in query and '全日制' not in context.replace('非全日制',''):
        return 'full_time'
    if '非应届' in query and '非应届' not in context:
        return 'not_fresh_graduate'
    if re.search(r'不是(?:应届|全日制)|不属于(?:应届|全日制)', query) and '非应届' not in context and '非全日制' not in context:
        return 'negated_status'
    if '不需要报名' in query and not re.search(r'不需要报名|无需报名|免于报名', context):
        return 'no_enrollment_needed'
    if ('未就业' in query or '未毕业' in query) and not any(term in context for term in ('未就业','未毕业','尚未毕业')):
        return 'not_employed'
    if '应届' in query and '非应届' not in query and '应届' not in context.replace('非应届',''):
        return 'fresh_graduate'
    if (re.search(r'地址|校址|在哪[里儿]', query) and '通讯地址' in row['body']
            and not re.search(r'通讯|办公室', query)):
        return 'correspondence_address'  # An office's correspondence address is not campus-location evidence.
    if re.search(r'报名|网报', query) and any(t in query for t in ['时间','何时','什么时候','截止','哪天','起止','啥时候','几点']):
        if not re.search(r'报名时间|报名.{0,6}截止|截止.{0,6}报名', row['body']):
            return 'enrollment_time_window'
        if not re.search(r'20\d{2}年|\d{1,2}[：:]\d{2}', row['body']):
            return 'enrollment_time_value'
    if '报考条件' in query and '报考' not in row['body'] and '四、报考条件' not in row['locator']:
        return 'admission_condition'
    return False


def _scoring_terms(indexed_terms, vocab):
    """Extend BM25 scoring terms with curated paraphrases; coverage stays on the raw query."""
    if not SYNONYMS_ENABLED:
        return set(indexed_terms)
    expanded = set(indexed_terms)
    for term in indexed_terms:
        for synonym in SYNONYM_MAP.get(term, ()):
            if synonym in vocab:
                expanded.add(synonym)
    return expanded


def search(query: str, db_path: Path = DEFAULT_DB_PATH, limit: int = 5, *, embedding_client=None) -> dict:
    query=query.strip()
    if not query or len(query)>1000 or not 1<=limit<=5:
        raise ValueError('query must contain 1–1000 characters; limit must be 1–5')
    state,documents,rows,corpus=load_snapshot(db_path)
    built_at = state['built_at']
    original_query = query
    query = normalize_query(query)
    # Negations remain in the original query and are matched against the evidence.
    # Do not reject the whole question: the Agent can compare the requested condition
    # with the retrieved paragraph and state uncertainty when evidence is incomplete.
    if any(word in query for word in ['今年','明年','去年']):
        return no_results(original_query,built_at,'请明确招生年度；当前资料标题标示为2027年，不能用发布时间代替适用年度。')
    years = set(re.findall(r'20\d{2}', query))
    codes = set(re.findall(r'(?<!\d)\d{4,5}(?!\d)',query)) - years
    cohort = re.search(r'(20\d{2})年?(?:的|北工大|北京工业大学)?(?:全国)?(?:非全日制|全日制)?(?:硕士|研究生|研考|招生|报考条件)', query)
    requested_year = int(cohort[1]) if cohort else None
    if requested_year and not any(admission_year(d['title']) == requested_year for d in documents.values()):
        return no_results(original_query,built_at,'当前收录资料未覆盖所问招生年度，未找到相关依据。')
    from retrieval import media_caption_index
    media_notes = media_caption_index.chunk_notes_map(db_path, documents, rows)
    search_corpus = [
        doc_tokens + tokens(' '.join(media_notes[row['id']])) if row['id'] in media_notes else doc_tokens
        for row, doc_tokens in zip(rows, corpus)
    ]
    terms = set(tokens(query))
    vocab = {term for doc in search_corpus for term in doc}
    if not rows:
        return no_results(original_query,built_at)
    # Unknown conversational words must not switch BM25 off for every known term.
    indexed_terms=terms & vocab
    lexical_valid=bool(indexed_terms)
    # Preserve distinctive quoted/topic names such as a file's unique verification phrase.
    # Generic conversational terms cannot stand in for a rarer explicit subject in the same query.
    generic={'内容','资料','文件','文档','说明','相关','具体','提到','查找','查询','核验','目录','档案','时间','开始','结束','通知'}
    rare_anchors={t for t in terms & vocab if t not in generic and sum(t in ts for ts in search_corpus)<=2}
    scoring_terms = _scoring_terms(indexed_terms, vocab)
    scores = BM25Plus(search_corpus).get_scores(sorted(scoring_terms)) if lexical_valid else [0]*len(rows)
    semantic, usage, reason = {}, {}, None
    try:
        semantic,usage=semantic_scores(original_query,db_path,rows,state['checksum'],embedding_client)
        threshold=(embedding_client or EmbeddingClient()).settings.min_similarity
        if media_notes:
            for cid, sim in media_caption_index.cloud_dense_chunk_scores(db_path, original_query, documents, rows, client=embedding_client).items():
                if sim > semantic.get(cid, -1.0):
                    semantic[cid] = sim
    except (EmbeddingError,sqlite3.Error,OSError,DomainDenied) as error:
        reason=getattr(error,'code','embedding_storage_unavailable')
        threshold=1.0
    def _rank(relax: frozenset[str]):
        lexical_part, dense_part, relaxed = [], [], {}
        for row, doc_tokens, score in zip(rows, search_corpus, scores):
            document = documents[row['document_id']]
            notes = media_notes.get(row['id'])
            eff_row = {**row, 'body': row['body'] + '\n' + '\n'.join(notes)} if notes else row
            blocked = _hard_filter_reason(eff_row, document, query, years, codes, requested_year)
            if HARD_FILTERS and blocked:
                if blocked not in relax:
                    continue
                # Relaxation never admits a document whose own title contradicts the
                # queried year: an evidence-shape gap is not a licence to mix cohorts.
                if years and any(year not in document['title'] for year in years):
                    continue
            # Admissions scope can be established by the actual document title, not
            # publication time. Unknown topics still fail the vocabulary guard above.
            matched = indexed_terms.intersection(doc_tokens + tokens(document['title']))
            # Measure coverage only over indexed query terms. OOV paraphrases do not
            # veto valid BM25 hits; source and annual/object filters above still apply.
            subject_ok=not rare_anchors or flexible_facet(query) or rare_anchors.intersection(tokens(eff_row['body']+' '+row['context']))
            coverage_ratio=COVERAGE_RATIO
            required=max(1,math.ceil(len(indexed_terms)*coverage_ratio)) if coverage_ratio>0 else 0
            if lexical_valid and subject_ok and len(matched)>=required and indexed_terms.intersection(tokens(eff_row['body'])):
                lexical_part.append((row,float(score)))
                if blocked:
                    relaxed[row['id']]=blocked
            similarity=semantic.get(row['id'],-1)
            if semantic_relevant(query,eff_row,document,similarity,threshold,rare_anchors):
                dense_part.append((row,similarity))
        lexical_part.sort(key=lambda x:(-x[1],x[0]['id']))
        dense_part.sort(key=lambda x:(-x[1],x[0]['id']))
        return lexical_part, dense_part, relaxed

    lexical, dense, relaxed_filters = _rank(frozenset())
    relaxation = {'applied': False, 'reasons': [], 'hits': 0}
    if HARD_FILTERS and not lexical and not dense:
        wants_attribute = bool(ATTRIBUTE_QUERY.search(query))
        if RELAX_ON_EMPTY or (RELAX_ATTRIBUTE and wants_attribute):
            lexical, dense, relaxed_filters = _rank(RELAXABLE_REASONS)
            relaxation = {'applied': bool(relaxed_filters), 'hits': len(relaxed_filters),
                          'reasons': sorted(set(relaxed_filters.values()))}
    fused={}
    for route in (lexical[:20],dense[:20]):
        for rank,(row,_) in enumerate(route,1):
            key=row['id']
            if key not in fused:fused[key]=[row,0.0]
            fused[key][1]+=1/(60+rank)
    candidates=sorted(fused.values(),key=lambda x:(-x[1],x[0]['id']))
    hits=[]
    for row,score in candidates[:limit]:
        hit=make_hit(row,documents[row['document_id']],score,db_path)
        if row['id'] in relaxed_filters:
            hit['relaxed_filter']=relaxed_filters[row['id']]
        hits.append(hit)
    result=({'kind':'retrieval','status':'ok','query':original_query,'message':'以下仅为已收录资料中的检索依据，请核对年度、对象及原文。','indexed_at':built_at,'hits':hits}
            if hits else no_results(original_query,built_at))
    m62_unauthorized = (os.environ.get('BJUT_M62_REAL_MODE','').lower() == 'true'
                        and os.environ.get('BJUT_M62_PROVIDER_AUTHORIZED','').lower() != 'true')
    status = 'm62_authorization_required' if m62_unauthorized else reason or 'ready'
    result.update(retrieval_mode='hybrid' if reason is None else 'bm25',embedding_status=status,embedding_usage=usage)
    result['relaxation']=relaxation
    if relaxation['applied']:
        result['message']+=' 严格条件下无结果，已按受控规则放宽证据形态过滤；请核对原文是否直接支持结论。'
    if m62_unauthorized:
        result['message'] += ' M6.2真实请求未授权，本次仅展示本地BM25检索依据。'
    elif reason=='space_egress_denied':
        result['message']+=' 当前资料域禁止外发，仅执行本地关键词检索，未调用云端向量。模拟通知非学校实际政策。'
    elif reason and reason!='embedding_disabled':result['message']+=' 语义检索暂不可用，本次已降级为有效的关键词检索。'
    # A source can change while we wait for the provider. Recheck locally before returning.
    validate_evidence(result,db_path)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description='Build local index; opt-in embeddings may call Bailian. No document/FAQ overwrites.')
    parser.add_argument('command', choices=['rebuild','embed'])
    parser.add_argument('--db',type=Path,default=DEFAULT_DB_PATH)
    args = parser.parse_args()
    try:
        result = build_index(args.db.resolve()) if args.command=='rebuild' else prepare_embeddings(args.db.resolve())
    except (IndexUnavailable,sqlite3.Error,OSError) as error:
        print(json.dumps({'error':str(error)},ensure_ascii=False))
        return 2
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
