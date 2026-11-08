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

VERSION = 'paragraph-jieba0421-bm25plus-v2'
STOP = set('的 了 和 与 及 在 是 有 吗 呢 啊 我 你 请 请问 想 了解 什么 哪些 哪里 哪儿 如何 怎么 是否 可以 需要 能 多少 时候 什么时候 这个 那个 学校 北工大 北京工业大学 人 人员 有关 关于 相关 信息 资料 一下 区别 不同'.split())
tokenizer = jieba.Tokenizer()
import tempfile
tokenizer.tmp_dir = tempfile.gettempdir()
tokenizer.cache_file = 'jieba-0.42.1.cache'
jieba.setLogLevel(logging.WARNING)
token_lock = RLock()


class IndexUnavailable(ValueError):
    pass


def tokens(text: str) -> list[str]:
    with token_lock:
        result = tokenizer.lcut(text.lower(), HMM=False)
    return [t for t in result if len(t) > 1 and re.fullmatch(r'[a-z0-9\u4e00-\u9fff]+', t)
            and t not in STOP and (not t.isdigit() or t == '1105')]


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


def paragraphs(body: str, *, allow_latin=False):
    section, parent, parent_number = '', '', 0
    parts = re.split(r'\n\s*\n', body)
    position = 0
    while position < len(parts):
        number = position + 1
        paragraph = parts[position]
        position += 1
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if re.match(r'^[一二三四五六七八九十]+、', paragraph) and len(paragraph) < 40:
            section = paragraph
            parent, parent_number = '', 0
            continue
        if re.match(r'^（[一二三四五六七八九十]+）',paragraph):
            parent, parent_number = paragraph, number
        context = parent if parent_number and parent_number != number else ''
        # Keep a condition introduction with its immediately following circled clauses.
        if re.search(r'(?:下列|以下)条件(?:之一)?[：:]$',paragraph):
            while position < len(parts) and re.match(r'^[①②③④⑤⑥⑦⑧⑨⑩]',parts[position].strip()):
                paragraph += '\n\n' + parts[position].strip()
                position += 1
        if paragraph.startswith('[原文图片') or re.fullmatch(r'附件.*\.(?:pdf|docx?)\s*\(https?://.*\)', paragraph, re.I):
            continue
        if not re.search(r'[\u4e00-\u9fff]', paragraph) and not (allow_latin and re.search(r'[a-zA-Z]{2,}',paragraph)):
            continue
        locator = f'正文第{number}段' + (f'至第{position}段' if position > number else '') + (f'；{section}' if section else '')
        if context:
            locator += f'；所属上文第{parent_number}段'
        yield paragraph, locator, context, tokens(paragraph + ' ' + section + ' ' + context)


def chunk_checksum(rows) -> str:
    payload = [[r[k] for k in ('id','document_id','body','locator','context','document_fingerprint','tokens_json')] for r in rows]
    # Keep historical web/text checksums; bind every newly populated physical page.
    for item,row in zip(payload,rows):
        if row['page_number'] is not None:item.append(row['page_number'])
    return sha256(json.dumps(payload, ensure_ascii=False, separators=(',',':')).encode('utf-8')).hexdigest()


def build_index(db_path: Path = DEFAULT_DB_PATH, *, embedding_client=None) -> dict:
    init_search_schema(db_path)
    with closing(connect(db_path)) as c:
        try:
            with c:
                c.execute("INSERT INTO retrieval_state(id,status) VALUES(1,'building') ON CONFLICT(id) DO UPDATE SET status='building',error=NULL")
            # Rows and ready state commit together; failure retains old chunks but blocks use.
            with c:
                c.execute('BEGIN IMMEDIATE')
                documents = [dict(r) for r in c.execute("SELECT * FROM documents WHERE enabled=1 ORDER BY id")]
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
                    for unit in units:
                        for body, locator, context, terms in paragraphs(unit['body'],allow_latin=document['source_kind']=='file'):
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


def _load_snapshot(db_path, *, validate_documents=True, include_corpus=True):
    """Shared local validity check; revalidation never embeds or re-ranks a question."""
    try:
        with closing(connect(db_path)) as c:
            c.execute('BEGIN')
            state = c.execute('SELECT * FROM retrieval_state WHERE id=1').fetchone()
            if state is None or state['status'] != 'ready' or state['version'] != VERSION:
                raise IndexUnavailable('检索索引未就绪或上次重建失败，请先执行索引准备命令。')
            manifest = json.loads(state['manifest'])
            documents = {r['id']:dict(r) for r in c.execute('SELECT * FROM documents WHERE enabled=1 ORDER BY id')}
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            revisions = dict(c.execute('SELECT document_id,revision FROM document_status_state')) if 'document_status_state' in tables else {}
            for document in documents.values():
                document['status_revision'] = revisions.get(document['id'], 0)
                if validate_documents and manifest.get(str(document['id'])) != source_fingerprint(document,db_path):
                    raise IndexUnavailable('资料已变化，检索索引需要重建，暂不返回旧片段。')
            all_rows = c.execute('SELECT * FROM chunks ORDER BY id').fetchall()
            if chunk_checksum(all_rows) != state['checksum']:
                raise IndexUnavailable('检索索引完整性检查失败，请重建索引。')
            rows = [dict(r) for r in all_rows if r['document_id'] in documents]
            corpus = [json.loads(r['tokens_json']) for r in rows] if include_corpus else []
    except (sqlite3.Error, json.JSONDecodeError, TypeError) as error:
        raise IndexUnavailable('无法读取检索索引，请检查本地存储并重建索引。') from error
    return dict(state),documents,rows,corpus


def load_snapshot(db_path):
    return _load_snapshot(db_path)


_history_evidence = ContextVar('history_evidence', default=None)


@contextmanager
def history_evidence_scope():
    """Reuse validation work only within one history GET, never inference or later GETs."""
    token = _history_evidence.set({})
    try:
        yield
    finally:
        _history_evidence.reset(token)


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
    return {'chunk_id':row['id'],'document_id':document['id'],'title':document['title'],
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
    terms = set(tokens(query))
    vocab = {term for doc in corpus for term in doc}
    if not rows:
        return no_results(original_query,built_at)
    # Unknown conversational words must not switch BM25 off for every known term.
    indexed_terms=terms & vocab
    lexical_valid=bool(indexed_terms)
    # Preserve distinctive quoted/topic names such as a file's unique verification phrase.
    # Generic conversational terms cannot stand in for a rarer explicit subject in the same query.
    generic={'内容','资料','文件','文档','说明','相关','具体','提到','查找','查询','核验','目录','档案','时间','开始','结束','通知'}
    rare_anchors={t for t in terms & vocab if t not in generic and sum(t in ts for ts in corpus)<=2}
    scores = BM25Plus(corpus).get_scores(sorted(indexed_terms)) if lexical_valid else [0]*len(rows)
    semantic, usage, reason = {}, {}, None
    try:
        semantic,usage=semantic_scores(original_query,db_path,rows,state['checksum'],embedding_client)
        threshold=(embedding_client or EmbeddingClient()).settings.min_similarity
    except (EmbeddingError,sqlite3.Error,OSError,DomainDenied) as error:
        reason=getattr(error,'code','embedding_storage_unavailable')
        threshold=1.0
    lexical, dense = [], []
    for row, doc_tokens, score in zip(rows, corpus, scores):
        document = documents[row['document_id']]
        context = row['body'] + ' ' + row['locator'] + ' ' + row['context']
        if any(topic in query and topic not in document['title'] + ' ' + context
               for topic in ('宿舍','空调','电费','食堂','猫咖','火星','图书馆')):
            continue
        if not evidence_facet(query,row['body']+' '+row['context']):
            continue
        if requested_year and admission_year(document['title']) != requested_year:
            continue
        if any(year not in document['title'] + context for year in years):
            continue
        if ('图书馆' in query and not years and re.search(r'开放|开馆|开放时间|几点|营业',query)
                and re.search(r'20\d{2}',document['title']) and int(re.search(r'20\d{2}',document['title'])[0]) < 2025):
            continue  # A dated historic notice is not evidence of current library hours.
        if any(code not in document['title'] + context for code in codes):
            continue
        if any(scope in query and scope not in document['title'] + context
               for scope in ['黑龙江','中国建筑科学研究院','中国航空工业规划设计研究院']):
            continue
        if '1105' in query and '1105' not in document['title'] + context:
            continue
        if '非全日制' in query and '非全日制' not in context:
            continue
        if '全日制' in query and '非全日制' not in query and '全日制' not in context.replace('非全日制',''):
            continue
        if '非应届' in query and '非应届' not in context:
            continue
        if re.search(r'不是(?:应届|全日制)|不属于(?:应届|全日制)',query) and '非应届' not in context and '非全日制' not in context:
            continue
        if '不需要报名' in query and not re.search(r'不需要报名|无需报名|免于报名',context):
            continue
        if ('未就业' in query or '未毕业' in query) and not any(term in context for term in ('未就业','未毕业','尚未毕业')):
            continue
        if '应届' in query and '非应届' not in query and '应届' not in context.replace('非应届',''):
            continue
        if (re.search(r'地址|校址|在哪[里儿]',query) and '通讯地址' in row['body']
                and not re.search(r'通讯|办公室',query)):
            continue  # An office's correspondence address is not campus-location evidence.
        if re.search(r'报名|网报',query) and any(t in query for t in ['时间','何时','什么时候','截止','哪天','起止','啥时候','几点']):
            if not re.search(r'报名时间|报名.{0,6}截止|截止.{0,6}报名',row['body']):
                continue
            if not re.search(r'20\d{2}年|\d{1,2}[：:]\d{2}',row['body']):
                continue
        if '报考条件' in query and '报考' not in row['body'] and '四、报考条件' not in row['locator']:
            continue
        # Admissions scope can be established by the actual document title, not
        # publication time. Unknown topics still fail the vocabulary guard above.
        matched = indexed_terms.intersection(doc_tokens + tokens(document['title']))
        # Measure coverage only over indexed query terms. OOV paraphrases do not
        # veto valid BM25 hits; source and annual/object filters above still apply.
        subject_ok=not rare_anchors or flexible_facet(query) or rare_anchors.intersection(tokens(row['body']+' '+row['context']))
        required=max(1,math.ceil(len(indexed_terms)*0.5))
        if lexical_valid and subject_ok and len(matched)>=required and indexed_terms.intersection(tokens(row['body'])):
            lexical.append((row,float(score)))
        similarity=semantic.get(row['id'],-1)
        if semantic_relevant(query,row,document,similarity,threshold,rare_anchors):
            dense.append((row,similarity))
    lexical.sort(key=lambda x:(-x[1],x[0]['id']))
    dense.sort(key=lambda x:(-x[1],x[0]['id']))
    fused={}
    for route in (lexical[:20],dense[:20]):
        for rank,(row,_) in enumerate(route,1):
            key=row['id']
            if key not in fused:fused[key]=[row,0.0]
            fused[key][1]+=1/(60+rank)
    candidates=sorted(fused.values(),key=lambda x:(-x[1],x[0]['id']))
    hits=[make_hit(row,documents[row['document_id']],score,db_path) for row,score in candidates[:limit]]
    result=({'kind':'retrieval','status':'ok','query':original_query,'message':'以下仅为已收录资料中的检索依据，请核对年度、对象及原文。','indexed_at':built_at,'hits':hits}
            if hits else no_results(original_query,built_at))
    m62_unauthorized = (os.environ.get('BJUT_M62_REAL_MODE','').lower() == 'true'
                        and os.environ.get('BJUT_M62_PROVIDER_AUTHORIZED','').lower() != 'true')
    status = 'm62_authorization_required' if m62_unauthorized else reason or 'ready'
    result.update(retrieval_mode='hybrid' if reason is None else 'bm25',embedding_status=status,embedding_usage=usage)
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
