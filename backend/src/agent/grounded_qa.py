"""Local document recall and bounded, source-preserving reading.

Optional pinned local vectors augment BM25; no cloud or portal collection.
"""
from __future__ import annotations

import math
import json
import re
from collections import Counter
from datetime import date

from rank_bm25 import BM25Plus
from agent import query_analysis
from agent import answer_task

MAX_DOCUMENTS = 4
MAX_CANDIDATES = 12
MAX_SECTION_CHARS = 3800
MAX_TOTAL_CHARS = 12000
PRIMARY_TITLE_COVERAGE = .5
DENSE_MIN_SCORE = .55
GENERIC = set('请 请你 告诉 我 一下 相关 信息 介绍 概况 概览 总结 主要 内容 可以 参与 参加 哪些 什么 需要 怎么 如何 是否 多少 时候 时间 本科生 学生 通知 报名 要求 方式 详细 全部 完整 奖项 资格 答辩 作品 联系'.split())
OVERVIEW = re.compile(r'相关信息|介绍|概况|概览|总结|主要内容|有哪些|哪些.*(?:比赛|竞赛|活动)|告诉我.*信息')


def terms(query):
    return set(query_analysis.analyze_query(query)['topic_terms'])


def intent(query):
    task=answer_task.plan(query)
    if task['objective'] in {'recommend','list'}:return 'overview'
    if task['objective']=='detail' and not task['complete_requested']:return 'detail'
    if OVERVIEW.search(query) or re.search(r'(?:哪些|什么|啥|哪几项|哪几种).{0,12}(?:比赛|竞赛|赛事|大赛|会议|讲座|活动)|完整|全部|所有|逐项|列出|列举', query):
        return 'overview'
    detail=re.search(r'报名|奖项|资格|答辩|作品|截止|何时|什么时候|几[点人]|是否|能否|可否|联系|费用|地址|地点|时间|条件|多少|能.*参加',query)
    return 'detail' if detail else 'overview'


def rank_documents(query, documents, rows, *, conditions=None, dense=None, media_notes_by_doc=None, media_notes_by_chunk=None):
    """Recall at document level; corroborating mentions cannot outrank primary titles.

    Return bounded candidates as well as selections so omitted/unmatched scope is
    observable. Equal titles on different documents are not treated as identity.
    """
    from retrieval.search import tokens
    from agent.section_read import body_sha256
    quoted = list(dict.fromkeys(re.findall(r'《([^》]+)》', query)))
    if len(quoted)>=2:
        selections, candidates, missing, seen = [], [], [], set()
        for title in quoted[:MAX_CANDIDATES]:
            ranked, meta=rank_documents('《'+title+'》',documents,rows)
            matching=[r for r in ranked if ' '.join(r[3]['title'].split())==' '.join(title.split())]
            if not matching: missing.append(title)
            candidates.extend(meta.get('candidates',[]))
            for r in matching:
                identity=(r[3]['title'],body_sha256(r[3].get('body','')))
                if identity not in seen: selections.append(r);seen.add(identity)
        return selections[:MAX_DOCUMENTS], {'mode':'bm25_document','intent':intent(query),
            'candidates':candidates,'selected':[r[3]['id'] for r in selections[:MAX_DOCUMENTS]],
            'bounded':len(selections)>MAX_DOCUMENTS or len(quoted)>MAX_CANDIDATES,
            'unmatched_subjects':missing,'collection_complete':False}
    frame=conditions or query_analysis.analyze_query(query)
    q = terms(query)
    # Audience words are a separate dimension: requiring a notice to repeat
    # "辅导员" verbatim would hide every competition addressed to a wider group.
    role_terms = {word for words in query_analysis.ROLE_WORDS.values() for word in words}
    topic_q = {t for t in q if t not in role_terms} or q
    if not q or not documents or not rows:
        return [], {'candidates': [], 'selected': [], 'bounded': False}
    docs = list(documents.values())
    doc_texts = {
        d['id']: d.get('body', '') + (
            '\n' + '\n'.join((media_notes_by_doc or {}).get(d['id']) or [])
            if (media_notes_by_doc or {}).get(d['id']) else ''
        )
        for d in docs
    }
    corpus = [query_analysis.lexical_tokens(d['title']+'\n'+doc_texts[d['id']]) for d in docs]
    df = Counter(t for ts in corpus for t in set(ts))
    # Unknown subject words must not silently disappear behind generic matches.
    known = {t for t in q if df[t]}
    if not known and not dense:
        return [], {'candidates': [], 'selected': [], 'bounded': False}
    weights = {t: math.log(1+(len(docs)+1)/(1+df[t])) for t in q}
    denominator = len(topic_q)
    scores = BM25Plus(corpus).get_scores(sorted(known))
    by_doc = {}
    for row in rows:
        by_doc.setdefault(row['document_id'], []).append(row)
    ranked = []; relevance={}; rejected=[]; expired=[]
    task=answer_task.plan(query)
    # Event heads are necessary subject evidence. A time-only article can
    # never stand in for the requested competition, meeting or activity.
    core=q & {'竞赛','会议','讲座','活动'}
    for doc, ts, score in zip(docs, corpus, scores):
        present = known.intersection(ts)
        coverage = len(present & topic_q)/denominator
        title_terms=query_analysis.lexical_terms(doc['title'])
        title_coverage = len(topic_q & title_terms)/denominator
        title_match = not quoted or any(' '.join(s.split()) in ' '.join(doc['title'].split()) for s in quoted)
        semantic=(dense or {}).get(doc['id'],{})
        semantic_supported=semantic.get('score',-1)>=DENSE_MIN_SCORE
        audience_hit=query_analysis.audience_match(query,doc['title'],doc_texts[doc['id']])
        # A source that names the asked-about group and carries the event head is
        # strong evidence even when the question's other words never appear in it.
        if ((coverage < .60 and not semantic_supported and not audience_hit) or not core.issubset(set(ts))
                or not title_match or not by_doc.get(doc['id'])):
            continue
        support=answer_task.source_support(task,doc['title'],doc_texts[doc['id']])
        if not support['accepted']:
            rejected.append({'document_id':doc['id'],'reason':support['reason']})
            continue
        audience=query_analysis.audience_support(frame,doc['title']+'\n'+doc_texts[doc['id']])
        dates=query_analysis.date_evidence(doc.get('body',''),doc['title'],as_of=date.fromisoformat(frame['as_of']),published_at=doc.get('published_at'))
        current_list=bool(frame['relative_time'] and intent(query)=='overview' and not quoted
                          and re.search(r'参加|参与|报名|可报|能报',query))
        if intent(query)=='overview' and not quoted and audience<0:continue
        if query_analysis.role_conflict(query,doc['title'],doc_texts[doc['id']]):
            rejected.append({'document_id':doc['id'],'reason':'audience_excluded'})
            continue
        if current_list and frame['registration_phase']=='open_only' and dates['availability'] in {'registration_upcoming','registration_ended'}:continue
        if current_list and dates['availability']=='registration_ended':
            # "可以参加" means still available; the ended source is reported as
            # coverage, not offered as a current option, and never silently lost.
            expired.append({'document_id':doc['id'],'title':doc['title'],
                            'availability':dates['availability']})
            rejected.append({'document_id':doc['id'],'reason':'registration_ended'})
            continue
        if (task['actionable'] and not frame['relative_time'] and not frame['explicit_years']
                and dates['availability']=='registration_ended'):
            rejected.append({'document_id':doc['id'],'reason':'application_ended'})
            continue
        primary=title_coverage>=PRIMARY_TITLE_COVERAGE and (not core or core.issubset(title_terms))
        relevance[doc['id']]={'primary':primary,'audience_support':audience,'availability':dates['availability'],
                             'purpose':support['purpose'],'audience_hit':audience_hit}
        if dense is not None:
            relevance[doc['id']].update(dense_score=round(semantic.get('score',0),6),
                                       semantic_candidate=semantic_supported)
        best = max(by_doc[doc['id']], key=lambda r: sum(weights[t] for t in present & query_analysis.lexical_terms(
            r['body'] + ('\n' + '\n'.join((media_notes_by_chunk or {}).get(r['id']) or []) if (media_notes_by_chunk or {}).get(r['id']) else '')
        )))
        if coverage<.60 and semantic_supported:best=semantic['base']
        ranked.append((title_coverage, coverage, float(score), doc, best))
    if dense is not None:
        lexical=sorted((r for r in ranked if r[1]>=.60),key=lambda r:-r[2])[:20]
        semantic=sorted((r for r in ranked if relevance[r[3]['id']]['semantic_candidate']),
                        key=lambda r:-dense[r[3]['id']]['score'])[:20]
        fused={r[3]['id']:0.0 for r in ranked}
        for route in (lexical,semantic):
            for position,row in enumerate(route,1):fused[row[3]['id']]+=1/(60+position)
        ranked=[(a,b,fused[d['id']],d,base) for a,b,score,d,base in ranked]
    time_order={'registration_open':4,'registration_upcoming':3,'deadline_not_passed_start_unconfirmed':2,'unknown':1,'registration_ended':0}
    # When the question names an audience, the source that states that audience
    # outranks a source that merely repeats the event word: the group is part of
    # the question, not a soft preference.
    ranked.sort(key=lambda r: (relevance[r[3]['id']]['audience_hit'],relevance[r[3]['id']]['primary'],
        relevance[r[3]['id']]['audience_support'],
        relevance[r[3]['id']]['purpose']=='application' if task['actionable'] else False,
        time_order[relevance[r[3]['id']]['availability']] if frame['relative_time'] or task['actionable'] else 0,r[2],r[1]),reverse=True)
    candidates = ranked[:MAX_CANDIDATES]
    # When primary documents exist, incidental reports mentioning the same event
    # are secondary evidence, not separate events or negative qualification proof.
    primary = [r for r in candidates if relevance[r[3]['id']]['primary']]
    # A notice addressed to the group the asker named is a candidate event even
    # when its title does not repeat the event category word.
    addressed = [r for r in candidates if relevance[r[3]['id']]['audience_hit']]
    if dense is not None:
        pool = ([r for r in candidates if relevance[r[3]['id']]['primary'] or
                 relevance[r[3]['id']].get('semantic_candidate')] or addressed or primary) or candidates
    else:
        pool = (addressed + [r for r in primary if r not in addressed]) or candidates
    if intent(query) == 'detail' and primary and not addressed:
        strongest=max(r[0] for r in primary)
        pool=[r for r in primary if r[0]>=strongest*.85]
    selected, seen = [], set()
    for row in pool:
        doc = row[3]
        identity = (doc['title'].strip(), body_sha256(doc.get('body', '')))
        if identity in seen: continue
        seen.add(identity)
        selected.append(row)
        if len(selected) == MAX_DOCUMENTS: break
    metadata = {'mode': 'hybrid_document' if dense is not None else 'bm25_document', 'intent': intent(query),'query_conditions':frame,
        'coverage_basis':'unweighted_normalized_topic_terms',
        'candidates': [{'document_id':r[3]['id'], 'title_coverage':round(r[0],3),
                        'coverage':round(r[1],3), **relevance[r[3]['id']]} for r in candidates],
        'selected':[r[3]['id'] for r in selected],
        'bounded': len(pool)>len(selected) or len(ranked)>MAX_CANDIDATES,
        'task':task,'rejected_candidates':rejected[:MAX_CANDIDATES],
        'expired_candidates':expired[:MAX_CANDIDATES],
        'collection_complete': False}
    return selected, metadata


def select_sections(body, query):
    """Use whole short sources, otherwise complete heading-delimited sections.

    Never turn a truncated paragraph into an assertion about the whole source.
    """
    overview = intent(query) == 'overview'
    if len(body) <= MAX_SECTION_CHARS:
        return [(body, 'whole_document', True)]
    positioned=bool(re.match(r'^## b\d{4} · ',body))
    starts = [0] + [m.start() for m in re.finditer(
        r'(?m)^[ \t]*(?:## b\d{4} · |第[^\n]{1,14}[章节]|[一二三四五六七八九十]+[、．.])[^\n]*', body) if m.start()]
    starts = sorted(set(starts)) + [len(body)]
    sections = [body[a:b] for a,b in zip(starts, starts[1:]) if body[a:b].strip()]
    if len(sections) == 1 and not overview:
        # Unheaded precise questions retain whole paragraphs and one neighbour.
        matches = list(re.finditer(r'[^\n]+(?:\n(?!\n)[^\n]+)*', body))
        q = terms(query) | ({'报名'} if '报名' in query else set())
        if matches:
            best = max(range(len(matches)), key=lambda i: sum(t in query_analysis.canonicalize(matches[i][0]) for t in q))
            a, b = matches[max(0,best-1)].start(), matches[min(len(matches)-1,best+1)].end()
            excerpt = body[a:b]
            if len(excerpt) <= MAX_SECTION_CHARS:
                return [(excerpt, 'related_paragraphs', a == 0 and b == len(body))]
    q = terms(re.sub(r'《[^》]+》', '', query)) or terms(query)
    # Action words distinguish, for example, registration from awards in details.
    facets = {t for t in ('报名', '奖项', '资格', '答辩', '作品', '联系', '分组') if t in query}
    def relevance(text):
        score=10*sum(t in text for t in facets)+sum(t in query_analysis.canonicalize(text) for t in q)
        if not overview:
            heading=text.strip().splitlines()[0]
            if re.match(r'(?:第[^\n]{1,14}[章节]|[一二三四五六七八九十]+[、．.])',heading):
                score+=20*sum(t in heading for t in facets)
            if re.search(r'时间|何时|什么时候|几号|截止|起止|哪天',query):
                # A registration title next to publication metadata does not
                # establish the registration window. Read the actual action's
                # date paragraph and its associated procedure section.
                score+=30*sum(bool(re.search(re.escape(facet)+r'[^\n]{0,55}(?:时间|截止)[^\n]{0,20}\d',text)) for facet in facets)
        return score
    scored = sorted(enumerate(sections), key=lambda x: relevance(x[1]), reverse=True)
    chosen, size = [], 0
    for index, text in scored:
        if not any(t in query_analysis.canonicalize(text) for t in q | facets): continue
        if not overview and facets and not any(t in text for t in facets): continue
        if len(text)>MAX_SECTION_CHARS: continue
        if size+len(text)>MAX_SECTION_CHARS: continue
        chosen.append((index,text)); size+=len(text)
        # Read all related dependencies that fit, rather than arbitrarily
        # stopping after two sections (e.g. dropping a separate date section).
    if not chosen and positioned:
        # Attachment filenames often do not repeat inside their contents. Read
        # complete positioned blocks within the existing bound, not zero text.
        for index,text in enumerate(sections):
            if size+len(text)<=MAX_SECTION_CHARS:
                chosen.append((index,text));size+=len(text)
        return [(text,'bounded_attachment_blocks',False) for _,text in chosen]
    return [(text, 'complete_related_sections', False) for _,text in sorted(chosen)]


def explicit_document_ids(query, documents, planned_title=''):
    """Bind a named source before semantic expansion; planner titles need user support."""
    def normalized(value):
        return ''.join(c.lower() for c in value if c.isalnum())
    original=normalized(query)
    matches=[(ident,normalized(doc['title'])) for ident,doc in documents.items()
             if len(normalized(doc['title']))>=8 and normalized(doc['title']) in original]
    # A shorter title contained in a named full title is not another requested source.
    matches=[(i,t) for i,t in matches if not any(t!=other and t in other for _,other in matches)]
    if matches:return [i for i,_ in matches]
    title=normalized(planned_title)
    if len(title)>=8 and title in original:
        return [i for i,d in documents.items() if normalized(d['title'])==title]
    return []


def search_and_read(query, target, rewritten_query=None, *, use_vectors=False, document_ids=None,
                    target_title='',
                    exclude_items=None, search_topic='', required_items=None, evidence_mode=False,
                    summary_query=None, constraint_query=None):
    from retrieval.search import load_snapshot, make_hit
    from integrations.local_model import evidence_allowed
    from agent import section_read
    asked_items = []
    for item in required_items or []:
        normalized = ' '.join(str(item).split())[:200]
        if normalized and normalized not in asked_items:
            asked_items.append(normalized)
        if len(asked_items) == 8:
            break
    reading_query = query + (('\n待核实事项：' + '；'.join(asked_items)) if asked_items else '')
    state, documents, rows, _ = load_snapshot(target)
    full_ids = [row['id'] for row in rows] if evidence_mode else []
    from security.cloud_scope import allowed_document_ids, material_scope, configuration as cloud_configuration
    cloud = cloud_configuration(target)
    # One policy load decides the whole cloud scope. A named batch still binds
    # every source's exact fingerprint; a library batch admits each enabled
    # document of this space, and per-read version checks still apply.
    if cloud:
        visible = allowed_document_ids(target, documents, cfg=cloud)
        allowed = {k: v for k, v in documents.items() if k in visible}
    else:
        allowed = {k: v for k, v in documents.items() if evidence_allowed(target, v)}
    from persistence.asset_store import filter_documents, related_ids, requested_ids
    allowed = filter_documents(target, allowed)
    rows = [row for row in rows if row['document_id'] in allowed]
    named_ids=(explicit_document_ids(constraint_query or query,allowed,target_title)
               or explicit_document_ids(query,allowed,target_title))
    if named_ids:
        document_ids=named_ids
    if not document_ids:
        requested=requested_ids(target,query)
        if requested and len(requested)<=MAX_DOCUMENTS:
            document_ids=requested
    if document_ids:
        original_ids = list(document_ids)
        related = related_ids(target, original_ids)
        # Keep the existing reading bound while bringing a focused notice's attachments into scope.
        candidates = [did for did in related if did in allowed and did not in original_ids]
        query_terms = set(query)
        candidates.sort(key=lambda did: len(query_terms & set(allowed[did].get('body',''))), reverse=True)
        document_ids = (original_ids + candidates)[:MAX_DOCUMENTS]
    dense=None;vector_meta={}
    focused = document_ids is not None and bool(document_ids)
    excluded = set()
    if exclude_items and not focused:
        from conversations.conversation_intent import excluded_document_ids
        excluded = excluded_document_ids(allowed, exclude_items, search_topic)
        allowed = {did:doc for did,doc in allowed.items() if did not in excluded}
        rows = [row for row in rows if row['document_id'] not in excluded]
    if evidence_mode:
        from time import perf_counter
        from agent import evidence_reader
        from retrieval import evidence_retrieval
        if focused:
            if any(document_id not in allowed for document_id in document_ids):
                from integrations.llm_client import ModelError
                raise ModelError('sources_changed')
            anchors = list(dict.fromkeys(document_ids))
            if summary_query:
                anchors = anchors[:1] if not named_ids else list(named_ids)
            ranked = [(row['id'], 1.0) for did in anchors
                      for row in [next((r for r in rows if r['document_id'] == did), None)] if row]
            metadata = {'mode': 'conversation_focus_document', 'embedding_status': 'not_used'}
        elif summary_query and re.search(r'《[^》]+》', constraint_query or query):
            ranked, metadata = [], {'mode': 'named_document_missing', 'embedding_status': 'not_used'}
        else:
            rows = [row for row in rows if evidence_reader.compatible(
                constraint_query or query, allowed[row['document_id']]['title'])]
            ranked, metadata = evidence_retrieval.recall(
                query, allowed, rows, state, full_ids, evidence_retrieval.configuration(target) or {}, target=target)
        chunks = {row['id']: row for row in rows}
        selected, seen = [], set()
        for chunk_id, score in ranked:
            row = chunks[chunk_id]
            doc_id = row['document_id']
            if doc_id in seen:
                continue
            seen.add(doc_id)
            selected.append((0, 0, score, allowed[doc_id], row))
            if len(selected) == evidence_reader.MAX_CANDIDATES:
                break
        if summary_query and not focused:
            selected = selected[:1]
        read_started = perf_counter()
        from retrieval import media_caption_index
        notes_by_chunk = media_caption_index.chunk_notes_map(target, allowed, rows)
        local, reads, reading = evidence_reader.read_selected(
            reading_query, target, selected, rows, asked_items,
            summarize=bool(summary_query), focused=focused,
            media_notes_by_chunk=notes_by_chunk)
        metadata.update(candidates=len(selected), read_documents=len(reading['read_documents']),
                        characters=reading['characters'], adjacent_characters=reading['adjacent_characters'],
                        segments=len(reads), reading_ms=round((perf_counter() - read_started) * 1000, 2))
        return {'local': local, 'expanded_reads': reads, 'retrieval_pipeline': [metadata],
                'output': {'status': 'ok' if reads else 'no_results',
                           'embedding_status': metadata['embedding_status']}}
    if focused:
        from integrations.llm_client import ModelError
        if len(document_ids) > MAX_DOCUMENTS or any(i not in allowed for i in document_ids):
            raise ModelError('sources_changed')
        selected = []
        outside_year_scope = []
        date_query=re.sub(r'《[^》]*》', '', query)
        # A year in an explicitly selected filename identifies the source. It
        # does not exclude older policies or historical dates inside that file.
        from persistence.asset_store import child_version
        for did in document_ids:
            version=child_version(target,did)
            if version:date_query=date_query.replace(version['asset_name'],'')
        requested_years = set(query_analysis.analyze_query(date_query)['explicit_years'])
        for did in document_ids:
            row = next((r for r in rows if r['document_id'] == did), None)
            if row is None: raise ModelError('sources_changed')
            dates = query_analysis.date_evidence(allowed[did].get('body', ''), allowed[did]['title'])
            dated_years = {value[:4] for fact in dates['facts'] for value in (fact.get('start'),fact.get('end')) if value}
            if (requested_years and dated_years and not requested_years.intersection(dated_years)
                    and not requested_years.intersection(re.findall(r'20\d{2}', allowed[did].get('body','')))):
                outside_year_scope.append(did)
                continue
            selected.append((1.0, 1.0, 1.0, allowed[did], row))
        metadata = {'mode':'conversation_focus_document', 'intent':intent(query),
                    'selected':[r[3]['id'] for r in selected], 'candidates':[], 'bounded':False,
                    'outside_year_scope':outside_year_scope,
                    'collection_complete':False}
    elif use_vectors:
        from retrieval.hybrid_search import dense_candidates
        from security.cloud_embedding import configuration as cloud_embedding
        cloud_vectors=bool(cloud_embedding(target))
        if cloud_vectors:
            from retrieval.cloud_retrieval import dense_candidates
        from integrations.llm_client import ModelError
        from integrations.embedding_client import EmbeddingError
        try:
            dense,vector_meta=dense_candidates(query,target,allowed,[r for r in rows if r['document_id'] in allowed])
        except EmbeddingError as error:
            if not cloud_vectors:raise
            vector_meta={'embedding_status':'degraded','embedding_error':error.code,'provider':'bailian'}
        except ModelError as error:
            if error.code not in {'local_retrieval_uncertain','local_retrieval_unavailable','local_model_busy','local_retrieval_index_invalid'}:raise
            vector_meta={'embedding_status':'degraded','embedding_error':error.code}
    if not focused:
        from retrieval import media_caption_index
        notes_by_chunk = media_caption_index.chunk_notes_map(target, allowed, rows)
        notes_by_doc: dict[int, list[str]] = {}
        for row in rows:
            if row['id'] in notes_by_chunk:
                notes_by_doc.setdefault(row['document_id'], []).extend(notes_by_chunk[row['id']])
        selected, metadata = rank_documents(
            query, allowed, rows, dense=dense,
            media_notes_by_doc=notes_by_doc, media_notes_by_chunk=notes_by_chunk,
        )
    # One fallback may reuse the native plan, without discarding topic anchors.
    if (not focused and not selected and rewritten_query and rewritten_query.strip()!=query.strip()
            and query_analysis.safe_rewrite(query,rewritten_query)):
        fallback,detail=rank_documents(
            rewritten_query, allowed, rows, conditions=query_analysis.analyze_query(query),
            dense=dense, media_notes_by_doc=notes_by_doc, media_notes_by_chunk=notes_by_chunk,
        )
        if fallback:
            selected=fallback;metadata=detail
            metadata['fallback_query']=rewritten_query
            metadata['query_conditions']=query_analysis.analyze_query(query)
    if use_vectors and not focused:
        metadata.update(vector_meta,mode='hybrid_document' if dense is not None else 'bm25_document',
                        fusion='rrf_document_k60' if dense is not None else None,
                        dense_min_score=DENSE_MIN_SCORE,reranker=None,
                        embedding_status='ready' if dense is not None else 'degraded')
    # Retrieval coverage is reported, not inferred: the caller can distinguish a
    # library with no match from a vector route that was unavailable this turn.
    metadata['index_coverage'] = {
        'material_scope': material_scope(cloud) if cloud else 'local',
        'scope_documents': len(documents), 'keyword_documents': len(allowed),
        'vector_documents': len(dense) if (use_vectors and not focused and dense is not None) else 0,
        'vector_route': bool(use_vectors and not focused)}
    metadata['excluded_document_ids'] = sorted(excluded)
    metadata['asked_items'] = asked_items
    local, reads, total = {}, {}, 0
    unreadable=[]
    for _, _, score, document, row in selected:
        base = make_hit(row, document, score, target)
        try:
            seed = section_read.read_best_candidate(reading_query, {'base':('L1',base)}, target)
        except (ValueError, OSError):
            # A source whose stored text cannot be re-read is reported as
            # unavailable instead of aborting the whole retrieval branch.
            unreadable.append(document['id'])
            continue
        from documents.pdf_documents import document_pages
        pages = document_pages(document)
        scopes = [(p['body'],p['page_number']) for p in pages if p['body']] if pages else [(document.get('body',''),None)]
        document_chars=0
        for scope,page in scopes:
            locator_cursor = 0
            for excerpt, strategy, whole in select_sections(scope, reading_query):
                if strategy=='bounded_attachment_blocks':metadata['bounded']=True
                if total+len(excerpt)>MAX_TOTAL_CHARS or document_chars+len(excerpt)>MAX_SECTION_CHARS:
                    metadata['bounded']=True; continue
                offset = scope.find(excerpt, locator_cursor)
                if offset < 0:
                    offset = scope.find(excerpt)
                if offset < 0:
                    # Section selection is required to return an exact source
                    # slice.  Failing closed keeps the branch from inventing a
                    # locator for transformed text.
                    continue
                end = offset + len(excerpt)
                locator_cursor = end
                page_row = next((r for r in rows if r['document_id']==document['id'] and r.get('page_number')==page), None)
                if page_row is None: continue
                key='L'+str(len(reads)+1)
                hit = make_hit(page_row,document,score,target)
                locator = ((f'物理第{page}页；页内字符{offset + 1}—{end}' if page else
                            f'正文字符{offset + 1}—{end}') +
                           ('；全文' if whole else '；相关完整章节/段落'))
                read = dict(seed, citation_key=key, excerpt=excerpt,
                    excerpt_sha256=section_read.body_sha256(excerpt), _base_hit=hit,
                    strategy=strategy, locator=locator,
                    complete=True, parent_complete=whole and len(scopes)==1,
                    required_items=[], page_number=page, parent_characters=len(document.get('body','')),
                    offset=offset, end=end,
                    asked_item_coverage=[{'key': item,
                        'covered': bool(terms(item)) and terms(item).issubset(terms(excerpt))}
                        for item in asked_items])
                section_read.validate_read(read,target)
                reads[key]=read; local[key]=(key,hit); total+=len(excerpt); document_chars+=len(excerpt)
    metadata['read_documents']=sorted({r['document_id'] for r in reads.values()})
    metadata['unread_candidates']=[d for d in metadata['selected'] if d not in metadata['read_documents']]
    if unreadable:metadata['unreadable_documents']=sorted(unreadable)
    return {'local':local, 'expanded_reads':reads, 'retrieval_pipeline':[metadata],
        'query_conditions':query_analysis.analyze_query(query),
        'searched_local_queries':[query], 'output':{'status':'ok' if reads else 'no_results',
        'retrieval_mode':'conversation_focus' if focused else 'hybrid' if dense is not None else 'bm25',
        'embedding_status':'not_used' if focused else metadata.get('embedding_status','not_used'),'pipeline':[metadata],
        'complete_read':{'documents':len(metadata['read_documents']), 'segments':len(reads), 'characters':total,
                         'collection_complete':False}}}


REVIEW = '''检查并修订草稿，始终对照本条资料原文，不按逐字复述评分。
先核对资料是否真正解释所问主题，不能把其他通知的顺带提及当成独立事项。
概览：核对原文已有且影响用户行动的信息是否遗漏（对象/资格、时间阶段、方式及先后步骤、材料/作品、结果/奖项）；只保留适用于本题的内容，允许自然概括。
核对每一日期所修饰的阶段、计划时间与实际安排，发现原文日期看似矛盾时分别说明，禁止把分组窗口改成评审窗口。
检查限制、否定、年级、人数组别和比例，不把“仅限某对象”改成资格不明；原文给出限制已足以排除其他对象，不必另问是否所有人都能参加。
保留操作的先后关系和不同渠道职责，不把进入通知群等同于完成报名。联系人不完整时只说可见部分，不猜测。
只有当前完整原文确实缺少用户必要信息时才可说未说明；只读相关章节时只能说本轮证据未取得。不要泛加风险声明或复述检索过程。
本次输出是可直接展示的修订答案，不是审查意见。没有相关支持则paragraphs为空；citations仅用当前原文key。'''


def semantic_review_request(question, draft, cited_originals, trigger_reasons, schema):
    """Reuse the original-text review rules for the independent candidate Judge."""
    prompt=(REVIEW+'\n本轮只判断、不直接改写答案。逐项拆分草稿中的事实结论，只能对照该段引用的原文判断。'
            '另检查对象、时间、否定、范围、阶段和适用条件；不得用常识或模型记忆补证。'
            '每个段落至少返回一项。status只能为supported、contradicted或insufficient；'
            '引用原文明确支持才是supported。只输出符合JSON Schema的对象：'+
            json.dumps(schema,ensure_ascii=False,separators=(',',':')))
    payload={'question':question,'draft':draft,'cited_originals':cited_originals,
             'trigger_reasons':trigger_reasons}
    return [{'role':'system','content':prompt},
            {'role':'user','content':json.dumps(payload,ensure_ascii=False,separators=(',',':'))}]


_DATE_RANGE = re.compile(
    r'(?:(?:20\d{2})[年./-])?(?P<sm>\d{1,2})[月./-](?P<sd>\d{1,2})日?'
    r'\s*(?:至|到|[-—–~～])\s*'
    r'(?:(?:20\d{2})[年./-])?(?:(?P<em>\d{1,2})[月./-])?(?P<ed>\d{1,2})日?')
_EPISTEMIC_GAP = re.compile(r'(?:暂|尚)?(?:无|未|没有).{0,20}(?:信息|资料|说明|提及|明确|提供|找到|确认|证据)|(?:信息|资料|资格).{0,8}(?:不明|不详|不清楚|无法确认)')


def date_ranges(text):
    """Normalize interval facts, accepting natural Chinese or numeric dates."""
    found={}
    for match in _DATE_RANGE.finditer(text):
        sm,sd,em,ed=(int(match[k] or match['sm']) for k in ('sm','sd','em','ed'))
        if 1<=sm<=12 and 1<=em<=12 and 1<=sd<=31 and 1<=ed<=31:
            found[(sm,sd,em,ed)]=text[max(0,match.start()-35):min(len(text),match.end()+5)]
    return found


def missing_intervals(evidence, answer):
    wanted={k:v for row in evidence for k,v in date_ranges(row['excerpt']).items()}
    obtained=date_ranges('\n'.join(p.get('text','') for p in answer.get('paragraphs',[])))
    return [v for k,v in wanted.items() if k not in obtained]


def fact_warnings(evidence, answer, overview):
    """Narrow factual guards supplement, rather than replace, semantic review.

    No prose equality metric: normalize dates and common artifact terminology;
    prevent unsupported absence claims and organizational-role additions.
    """
    raw='\n'.join(row['excerpt'] for row in evidence)
    text='\n'.join(p.get('text','') for p in answer.get('paragraphs',[]))
    warnings=['日期范围应完整保留：'+v for v in missing_intervals(evidence,answer)] if overview else []
    if overview:
        for fact in query_analysis.missing_participant_ranges(evidence,answer):
            warnings.append('保留影响参赛/参会的组队人数范围，允许同义改写：'+fact['quote'])
        planned = re.search(r'(?:拟定|暂定|计划|预计|拟于)[^。\n]{0,70}(?:日|月)[^。\n]{0,35}',raw)
        if planned and not re.search(r'拟定|暂定|计划|预计|拟于',text):
            warnings.append('单独保留原文计划时间的口径及日期，不用后续流程日期替代：'+planned[0])
        for line in raw.splitlines():
            if re.search(r'准备|提交|录制|上传|携带|提供',line):
                for entity in set(re.findall(r'(?<![A-Za-z0-9])[A-Z][A-Z0-9]{1,7}(?![A-Za-z0-9])',line)):
                    aliases={'PPT':('演示文稿','幻灯片')}.get(entity,())
                    if entity.casefold() not in text.casefold() and not any(a in text for a in aliases):
                        warnings.append('保留作品/材料要求中的'+entity+'，其原文为：'+line)
    for marker in ('未提及','未明确','未说明','未提供','不涉及','主办','协办','承办','支持'):
        if marker in text and marker not in raw:
            warnings.append('删除原文不支持的“'+marker+'”断言；不要由本条资料推断其他资料的缺失或添加机构职责。')
    if _EPISTEMIC_GAP.search(text) and not _EPISTEMIC_GAP.search(raw):
        warnings.append('删除原文不支持的资料缺失/资格不明断言。')
    return warnings


def prune_invented_roles(evidence, answer):
    """Remove optional role/absence clauses unsupported by the actual source.

    A factual repair must not discard a useful whole notice because a model
    adds a publisher's role or an unasked gap. Clauses carrying action/qualification/date facts
    stay for the normal review and fail-closed checks instead of being cut.
    """
    import copy
    answer=copy.deepcopy(answer)
    raw='\n'.join(row['excerpt'] for row in evidence)
    absent={word for word in ('主办','协办','承办','支持','未提及','未说明','未明确','不涉及') if word not in raw}
    removed=0
    for paragraph in answer.get('paragraphs',[]):
        keep=[]
        for clause in re.split(r'(?<=[，,。；;\n])',paragraph.get('text','')):
            carries_fact=re.search(r'\d.{0,8}(?:年|月|日|人|级|%)|报名|作品|PPT|视频|资格|奖',clause)
            unproven_gap=bool(_EPISTEMIC_GAP.search(clause) and not _EPISTEMIC_GAP.search(raw))
            if (any(word in clause for word in absent) or unproven_gap) and not carries_fact:
                removed+=1;continue
            keep.append(clause)
        paragraph['text']=re.sub(r'[，,]([\n]|$)',r'。\1',''.join(keep)).strip()
    answer['paragraphs']=[p for p in answer.get('paragraphs',[]) if p['text']]
    return answer,removed


def restore_critical_source_facts(evidence,answer):
    """Bounded exact-source fallback for facts a generative repair still drops.

    Most prose stays a natural model summary. A short source quotation is safer
    than inventing or silently losing an actionable date/artifact. This is not
    a literal-match summary score and never adds a fact absent from evidence.
    """
    source='\n'.join(r['excerpt'] for r in evidence)
    text='\n'.join(p.get('text','') for p in answer.get('paragraphs',[]))
    obtained=date_ranges(text)
    quotes=[]
    for row in evidence:
        raw=row['excerpt']
        for match in _DATE_RANGE.finditer(raw):
            if any(key not in obtained for key in date_ranges(match[0])):
                start=raw.rfind('\n\n',0,match.start())
                start=start+2 if start>=0 else 0
                end=raw.find('\n\n',match.end());end=len(raw) if end<0 else end
                quote=raw[start:end].strip()
                if len(quote)<=240: quotes.append((row['key'],quote))
        planned=re.search(r'(?:拟定|暂定|计划|预计|拟于)[^。\n]{0,70}(?:日|月)[^。\n]{0,35}',raw)
        if planned and not re.search(r'拟定|暂定|计划|预计|拟于',text):
            quotes.append((row['key'],planned[0]))
        for line in raw.splitlines():
            if re.search(r'准备|提交|录制|上传|携带|提供',line) and len(line)<=240:
                for entity in set(re.findall(r'(?<![A-Za-z0-9])[A-Z][A-Z0-9]{1,7}(?![A-Za-z0-9])',line)):
                    aliases={'PPT':('演示文稿','幻灯片')}.get(entity,())
                    if entity.casefold() not in text.casefold() and not any(a in text for a in aliases):
                        quotes.append((row['key'],line.strip()))
    quotes=list(dict.fromkeys(quotes))
    for fact in query_analysis.missing_participant_ranges(evidence,answer):
        row=next((r for r in evidence if fact['quote'] in r['excerpt']),None)
        if row:quotes.append((row['key'],fact['quote']))
    if not quotes or sum(len(q) for _,q in quotes)>450 or not answer.get('paragraphs'): return answer,0
    for key,quote in quotes:
        assert any(r['key']==key and quote in r['excerpt'] for r in evidence)
        addition='\n\n原通知还注明：“'+quote+'”。'
        paragraph=next((p for p in answer['paragraphs'] if key in p['citations'] and len(p['text'])+len(addition)<=1000),None)
        if paragraph: paragraph['text']+=addition
        elif len(answer['paragraphs'])<2:
            answer['paragraphs'].append({'text':addition.strip(),'citations':[key]})
        else: return answer,0
    return answer,len(quotes)


def clarify_temporal_framing(frame, dates, answer):
    """Normalize optional opening framing against known registration dates.

    Keep the model's source-based facts and qualifications intact. This only
    replaces a generic current-participation headline, never a date/eligibility
    statement or an unknown registration state.
    """
    import copy
    if not frame.get('relative_time') or dates['availability'] not in {'registration_upcoming','registration_ended'}:
        return answer,0
    answer=copy.deepcopy(answer);changed=0
    phrase='可提前关注' if dates['availability']=='registration_upcoming' else '需核对后续安排'
    relative=r'(?:现阶段|当前|目前|现在)'
    claim=r'可(?:以)?(?:直接|实际)?(?:参加|参与|参赛)'
    for paragraph in answer.get('paragraphs',[]):
        text=paragraph.get('text','')
        end=re.search(r'[。；\n]',text)
        cutoff=end.start() if end else len(text)
        opening=text[:cutoff]
        # Do not edit an opening containing a concrete condition or an action
        # date. Such conflicts must use the normal source review, not cleanup.
        if re.search(r'仅|限于|须|必须|不|未|无法|报名|截至|截止|\d{1,2}月\d{1,2}|\d{1,2}[./-]\d{1,2}',opening):continue
        def replace_direct(match):
            actor=match['actor']
            return match[0] if re.search(r'不|未|无法',actor) else actor+phrase
        updated=re.sub(relative+r'(?P<actor>[^。；\n]{0,14}?)'+claim,replace_direct,opening)
        updated=re.sub(claim+r'的?'+relative,phrase+'的',updated)
        if updated!=opening:
            paragraph['text']=updated+text[cutoff:];changed+=1
    return answer,changed


def temporal_warnings(frame, dates, answer):
    if not frame.get('relative_time'):return []
    text='\n'.join(p.get('text','') for p in answer.get('paragraphs',[]))
    claims_open=re.search(r'正在报名|报名已(?:经)?开始|已开放报名|目前.{0,8}可(?:以)?报名',text)
    if claims_open and dates['availability'] in {'registration_upcoming','registration_ended','deadline_not_passed_start_unconfirmed'}:
        return ['日期证据没有支持“当前已开放报名”的断言；分别说明尚未开始、已截止或只确认了截止日期，不把公布通知等同于报名开始。']
    if dates['availability'] in {'registration_upcoming','registration_ended'}:
        claims_current=re.finditer(r'(?:现阶段|当前|目前|现在)[^。；\n]{0,14}可(?:以)?(?:直接|实际)?(?:参加|参与|参赛)',text)
        if any(not re.search(r'不|未|无法',match[0]) for match in claims_current):
            return ['尚未开放或已截止的事项不能称为当前可参与；即将报名可标为“可提前准备/关注”，避免首句可参加、末句又不符合当前条件的矛盾。']
    return []


def question_for_document(query, title):
    """Give each branch its share of a jointly named question.

    Reviewing one document against a demand for two documents falsely marks
    that document insufficient. The original full query remains in graph state.
    """
    group = r'《[^》]+》(?:\s*(?:和|与|、|以及|及)\s*《[^》]+》)+'
    value, count = re.subn(group, lambda _: '《'+title+'》', query)
    return value.replace('分别', '') if count else query


def remove_unverified_gaps(group, answer):
    """Drop unsupported absence claims, retaining separate grounded facts.

    This never turns an unverified field into a negative fact. Semantic review
    and factual checks still apply to every remaining generated paragraph.
    """
    import copy
    answer=copy.deepcopy(answer)
    raw='\n'.join(r['excerpt'] for r in group)
    removed=0
    for paragraph in answer.get('paragraphs',[]):
        keep=[]
        for clause in re.split(r'(?<=[，,。；;\n])',paragraph.get('text','')):
            if _EPISTEMIC_GAP.search(clause) and not _EPISTEMIC_GAP.search(raw):
                removed+=1
            else:keep.append(clause)
        paragraph['text']=re.sub(r'[，,]($|\n)',r'。\1',''.join(keep)).strip()
    answer['paragraphs']=[p for p in answer.get('paragraphs',[]) if p['text']]
    return answer,removed


def presentation_warnings(query,answer):
    if not re.search(r'表格',query):return []
    text='\n'.join(p.get('text','') for p in answer.get('paragraphs',[]))
    return [] if re.search(r'(?m)^\s*\|?\s*:?-{3,}:?\s*\|\s*:?-{3,}:?(?:\s*\|[^\n]*)?\s*$',text) else ['用户明确要求表格：请在paragraphs.text中输出Markdown表格，包含表头、分隔行和有原文依据的数据行。']


def generate(workflow, state, format_prompt):
    """Generate from original text, then review against that same original text.

    Independent document answers are concatenated without a second lossy merge.
    This is a bounded local-model review, not a guarantee of semantic truth.
    """
    import json
    from agent.rag_agent import _parse_json
    from integrations.llm_client import ModelError
    groups = {}
    for row in state.get('evidence',[]): groups.setdefault(row['document_id'],[]).append(row)
    paragraphs, unknowns, checks = [], [], []
    frame=state.get('query_conditions') or query_analysis.analyze_query(state['query'])
    task=answer_task.plan(state['query'])
    comprehensive=intent(state['query'])=='overview' and task['objective'] not in {'recommend','list'}
    temporal_frame=dict(frame,relative_time=frame['relative_time'] or ['actionable_recommendation']) if task['actionable'] and not frame['explicit_years'] else frame
    for index,(document_id, group) in enumerate(groups.items()):
        if sum(len(r['excerpt']) for r in group)>MAX_SECTION_CHARS:
            raise ModelError('local_read_budget_exceeded')
        missing_item=answer_task.missing_specific_material(task,group)
        if missing_item:
            unknowns.append('本轮资料尚未核实是否需要“'+missing_item+'”；不能把未列出理解为不需要。')
            checks.append({'document_id':document_id,'method':'requested_material_evidence_gate',
                'assessment':{'relevant':True,'evidence_sufficient':False,'supported':False,
                    'essential_coverage':False,'scope':'none','issues':['缺少所问材料的直接依据']},
                'answer_scope':'none','fact_guard':{'unresolved':1,'repaired':False},
                'accepted_paragraphs':0})
            continue
        dates=query_analysis.date_evidence('\n\n'.join(r['excerpt'] for r in group),group[0]['title'],as_of=date.fromisoformat(frame['as_of']),published_at=group[0].get('published_at'))
        def warnings(value):
            return (presentation_warnings(state['query'],value)+fact_warnings(group,value,comprehensive)+temporal_warnings(temporal_frame,dates,value)
                    +query_analysis.phase_range_warnings(dates,value.get('paragraphs',[]))
                    +query_analysis.date_certainty_warnings(group,value.get('paragraphs',[]))
                    +query_analysis.answer_integrity_warnings(group,value.get('paragraphs',[])))
        payload = {'question':question_for_document(state['query'], group[0]['title']),
                   'intent':intent(state['query']), 'evidence':group,'task':task,
                   'query_conditions':frame,'date_evidence':dates,
                   'participant_ranges':[fact for row in group for fact in query_analysis.participant_ranges(row['excerpt'])],
                   'scope':{'collection_complete':False,'document_complete':all(r.get('parent_complete') for r in group)}}
        if task['objective'] in {'recommend','list'}:
            payload['candidate_scope']='本份资料只负责一个候选事项。用户说其他是相对之前已讨论的事项，不是要求这份原文另外列举其他事项；无需因没有其他候选的资料而拒答或添加缺项。'
        time_rule=('按query_conditions.as_of核对原文日期和资格。区分正在报名、即将报名、已截止和仅给出截止日期，不能把未来报名说成现已开放。用户明确只问正在报名时，不能把即将报名当作符合项；否则即将报名可作为可准备/可关注事项介绍。能够介绍已知资格、日程和步骤时，不必因开放状态有待确认而丢弃这些信息。日期提取只作辅助，原文仍是依据；发布时间不能代替报名或活动日期，原文明确即日起才可将发布日作为起点。' if frame['relative_time'] or task['actionable'] else '')
        request=[{'role':'system','content':format_prompt+time_rule+'本次仅根据这一份原文回答，不引入其他资料的缺失判断。不要在text中写资料未说明、未提及其他事项等缺失结论；需要的具体缺项仅放unknowns。不自行给发布单位添加主办、协办等原文没有的职责。'},
                 {'role':'user','content':json.dumps(payload, ensure_ascii=False,separators=(',',':'))}]
        style_rule='用户要求表格：paragraphs.text必须用Markdown表格列出所问字段及原文值，必须包含表头和例如“| --- | --- |”分隔行；保留citations。' if '表格' in state['query'] else ''
        style_rule+='内部b0001等块标识不作为答案正文；用原文页码或工作表位置说明来源。'
        request[0]['content']+=style_rule
        draft = workflow.model(state,'format:document:'+str(index),request,'none',json_mode=True,tools_enabled=False)
        state['format_calls']+=1
        payload['draft'],pruned=prune_invented_roles(group,_parse_json(draft.content))
        request[0]['content']=format_prompt+REVIEW+time_rule+style_rule
        request[0]['content']+='另输出assessment：relevant表示原文是否直接回答所问事项（顺带提及不算）；supported表示输出每一事实均有原文支持；essential_coverage表示与当前task相关的已有重要事实已概括，不要求补充原文没有的内容。scope为complete（本题已充分回答）、partial（已有可独立使用的答案，只缺部分所问字段）、none（没有可回答的事实）；evidence_sufficient表示能否充分回答全部所问字段。partial时必须保留有依据的paragraphs，并将具体未确认字段放unknowns，不能因一个未知字段丢弃其余已知事实。issues列未解决的问题。recommend/list不要按完整概览要求重复全部日程。无关原文返回空paragraphs，不编写相关性解释作为回答。'
        request[0]['content']+='检查输出结尾是否完整，尤其是不超过/至少/须提交之后的条件。保留本次实际写出的日期的拟定或暂定口径，不把计划说成最终确定。'
        request[1]['content']=json.dumps(payload,ensure_ascii=False,separators=(',',':'))
        reviewed=workflow.model(state,'format:review:'+str(index),request,'none',json_mode=True,tools_enabled=False)
        state['format_calls']+=1
        value,removed=prune_invented_roles(group,_parse_json(reviewed.content));pruned+=removed
        value,removed=remove_unverified_gaps(group,value);pruned+=removed
        value,framing_adjustments=clarify_temporal_framing(temporal_frame,dates,value)
        missing=warnings(value)
        repaired=False
        source_completions=0
        needs_summary=(task['objective'] in {'recommend','list'} and not task['complete_requested']
                       and sum(len(p.get('text','')) for p in value.get('paragraphs',[]))>350)
        if (missing or needs_summary) and value.get('paragraphs'):
            payload['draft']=value
            payload['unresolved_facts']=missing+(['摘要过长，请主动概括为150至250字，只保留候选名称、适用对象、关键时间与行动理由；用完整句子，不切断数量条件。'] if needs_summary else [])
            request[0]['content']+='检测到草稿中有待修正事实，逐项解决unresolved_facts。各阶段日期保留起止，不能只写开始日；材料要求不能丢弃；原文没有的断言应删除。重新输出可展示的答案及assessment，不输出审查意见。'
            request[1]['content']=json.dumps(payload,ensure_ascii=False,separators=(',',':'))
            repaired_answer=workflow.model(state,'format:repair:'+str(index),request,'none',json_mode=True,tools_enabled=False)
            state['format_calls']+=1
            value,removed=prune_invented_roles(group,_parse_json(repaired_answer.content));pruned+=removed;repaired=True
            value,removed=remove_unverified_gaps(group,value);pruned+=removed
            value,adjusted=clarify_temporal_framing(temporal_frame,dates,value);framing_adjustments+=adjusted
            missing=warnings(value)
        if missing and comprehensive:
            value,source_completions=restore_critical_source_facts(group,value)
            missing=warnings(value)
        assessment=value.get('assessment') or {}
        required={'relevant','evidence_sufficient','supported','essential_coverage','issues'}
        if (not required.issubset(assessment) or set(assessment)-required-{'scope'}
                or ('scope' in assessment and assessment['scope'] not in {'complete','partial','none'})):
            raise ModelError('answer_review_invalid')
        partial=bool(assessment.get('scope')=='partial' and value.get('unknowns') and not task['complete_requested'])
        accepted=bool(assessment['relevant'] and (assessment['evidence_sufficient'] or partial) and
                      assessment['supported'] and assessment['essential_coverage'] and not missing)
        fallback=False
        rejected_warnings=list(missing)
        if not accepted and not task['complete_requested'] and not presentation_warnings(state['query'],value):
            facts=answer_task.source_quotes(group,task)
            if facts:
                # A source quotation is a new, directly checked answer, not a
                # pass for the failed model draft. All text must exist in the
                # cited current read. Never use this for complete-list claims.
                quotes=[{'text':'原文可确认：\n'+ '\n'.join('- '+f['text'] for f in facts),
                         'citations':list(dict.fromkeys(f['key'] for f in facts))}]
                candidate={'paragraphs':quotes,'unknowns':[]}
                if not warnings(candidate):
                    value=candidate;accepted=True;fallback=True;partial=True;missing=[]
                    unknowns.append('已保留可直接核验的相关原文；其余内容本轮尚未形成可靠回答。')
        allowed={r['key'] for r in group}
        for paragraph in value.get('paragraphs',[]) if accepted else []:
            if not paragraph.get('citations') or any(k not in allowed for k in paragraph['citations']):
                raise ModelError('invalid_citations')
            paragraphs.append(paragraph)
        if assessment['relevant'] and not accepted:
            unknowns.append('本轮关于《'+group[0]['title']+'》的证据或答案检查未充分通过，暂未列入回答。')
        if accepted and (intent(state['query'])!='overview' or partial):
            unknowns.extend(('尚未核实：'+v for v in answer_task.candidate_unknowns(task,value.get('unknowns',[]))))
        checks.append({'document_id':document_id,'method':'bounded_source_quote_fallback' if fallback else 'local_model_review_against_original',
                       'rewritten':draft.content!=reviewed.content,'assessment':assessment,
                       'answer_scope':'partial' if partial else 'complete' if accepted else 'none',
                       'summary_rewrite_requested':needs_summary,
                       'rejected_draft_warnings':rejected_warnings if fallback else [],
                       'fact_guard':{'unresolved':len(missing),'repaired':repaired},
                       'removed_unsupported_clauses':pruned,
                       'source_fact_completions':source_completions,
                       'temporal_framing_adjustments':framing_adjustments,
                       'temporal_availability':dates['availability'],
                       'accepted_paragraphs':len(value.get('paragraphs',[])) if accepted else 0})
    owners={row['key']:row for group in groups.values() for row in group}
    shown={owners[key]['document_id'] for p in paragraphs for key in p['citations']}
    # Multiple subjects already get source-derived headings in the frontend.
    # Preserve the name when only one recommended subject survives review.
    if len(shown)==1 and paragraphs and task['objective'] in {'recommend','list'}:
        title=owners[paragraphs[0]['citations'][0]]['title']
        title=re.sub(r'^【[^】]+】\s*[-—－]?\s*','',title).strip()
        title=re.sub(r'([\\`*_\[\]<>])',r'\\\1',title)
        if title not in paragraphs[0]['text']:
            paragraphs[0]['text']='**'+title+'**\n\n'+paragraphs[0]['text']
    if len(paragraphs)>8: raise ModelError('local_read_budget_exceeded')
    pipeline=(state.get('retrieval_pipeline') or [{}])[0]
    if not groups:
        unknowns.append('当前已收录且可访问的资料中，未找到能直接回答本题的依据；这不代表其他未收录资料也没有相关信息。')
    if pipeline.get('bounded') or pipeline.get('unread_candidates'):
        unknowns.append('本轮按容量读取了部分相关资料，未核实全部相关资料。')
    if pipeline.get('outside_year_scope'):
        unknowns.append('已选资料中的明确日期不属于本次所问年份，本轮未取得所问年份的有效依据。')
    if pipeline.get('excluded_document_ids') and not groups:
        unknowns.append('本轮排除已讨论事项后，未取得其他事项的有效依据。')
    for title in pipeline.get('unmatched_subjects',[]):
        unknowns.append('本轮未取得《'+title+'》的有效依据。')
    state['answer']=json.dumps({'paragraphs':paragraphs,'unknowns':list(dict.fromkeys(unknowns))[:2]},ensure_ascii=False)
    state['answer_checks']=checks
