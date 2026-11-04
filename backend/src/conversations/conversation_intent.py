"""Topic-neutral intent guards. No library of business topics or answer facts."""
import re
from functools import lru_cache
from agent import query_analysis

# These are roles of information, not a catalogue of business subjects.
ATTRIBUTES = set('要求 条件 材料 时间 日期 方式 流程 步骤 地点 资格 信息 内容 细节 说明 注意事项 渠道 联系方式 费用 金额 原因 安排 手续 规定 政策 问题 时候 怎么 什么 哪些'.split())
ATTRIBUTES.update('推荐信 推荐函 申请表 登记表 成绩单 证明'.split())
ATTRIBUTES.update('人数 数量 上限 下限'.split())
META = set('合成 通知 公告 关于 组织 项目 介绍 概览 总结 资料 事项 选择 推荐'.split())
ALTERNATIVE = re.compile(r'(?:其他|其它|别的|另外的)\s*(?:的)?\s*(?P<tail>[^，,。？?]{1,60})')
BARE_ALTERNATIVE = re.compile(r'换一批|换几个|再来一批|再推荐|更多选择|其他的?[呢吗？?]*$|别的[呢吗？?]*$|还有[呢吗？?]*$')
LIST = re.compile(r'(?:有哪些|哪几(?:个|项|种|类)?|哪些|(?<!为)什么)(?P<tail>[^，,。？?]{1,60})')
CORRECTION = re.compile(r'^(?:你在说什么|你理解错了|不是这个意思|我不是这个意思)[，,。\s]*(?:我(?:是)?(?:问|想问)(?:你|的)?|我说的是|我要的是)?')


def clean_user_query(query):
    return CORRECTION.sub('', query.strip()).strip(' ，,。')


@lru_cache(maxsize=256)
def nouns(text):
    import jieba.posseg
    text = re.sub(r'20\d{2}年?|第[^\s《》（）()]{1,8}届', ' ', text)
    return [word for word, flag in jieba.posseg.cut(query_analysis.canonicalize(text))
            if len(word) >= 2 and (flag.startswith('n') or flag == 'vn')]


def head(text):
    # Explicit property words before an entity indicate a detail request.
    for word in nouns(text):
        if word not in META:
            return word
    properties = [(text.find(word),word) for word in ATTRIBUTES if 0 <= text.find(word) <= 6]
    return min(properties)[1] if properties else ''


def is_attribute(word):
    return word in ATTRIBUTES or any(word.endswith(role) and len(word)-len(role)<=4 for role in ATTRIBUTES)


def category(state):
    if state.get('search_topic'):
        return state['search_topic']
    for text in [state.get('topic_query', '')] + [i['title'] for i in state.get('items', [])]:
        choices = [w for w in nouns(text) if not is_attribute(w) and w not in META]
        if choices:
            return choices[-1]
    return ''


def explicit_subject(query):
    """An object explicitly named before the detail request outranks memory.

    Extract the user's wording, not a model-generated document ID. Comparisons,
    ordinal references, audiences and bare attributes keep their existing path.
    """
    query=clean_user_query(query)
    if re.search(r'比较|对比|相比|区别|差别|哪个更',query):return ''
    quoted=re.findall(r'《([^》]+)》',query)
    if quoted:return quoted[0] if len(quoted)==1 else ''
    if re.match(r'^(?:那)?(?:它|这个|那个|这项|那项|上述|上面|刚才|之前|前面|本次|该项|这次|第[一二三四五六七八九十\d])',query):return ''
    cue=(re.search(r'还有(?:什么|哪些)|(?:需要|有)(?:什么|哪些)|怎么|如何|什么时候|何时|几点',query)
         or re.search(r'要求|条件|资格|流程|方式|截止|开放时间|人数|数量|上限|下限|最多|最少|几人|几个人',query))
    if not cue:return ''
    subject=query[:cue.start()]
    subject=re.sub(r'^(?:请问|请介绍|请告诉我|我想了解|我想问|请帮我|那|那么)\s*','',subject)
    role_prefix=r'(?:(?:每队|每组|团队)(?:的)?)?(?:参赛)?(?:指导老师|指导教师|老师|教师|导师|学生|成员|队员)?'
    if re.fullmatch(role_prefix,subject.strip(' 的，,。？?')):return ''
    for pattern in query_analysis.AUDIENCES.values():subject=pattern.sub('',subject)
    subject=query_analysis.RELATIVE_TIME.sub('',subject)
    subject=re.sub(r'20\d{2}年?|今年|明年|去年','',subject).strip(' 的，,。？?')
    if re.fullmatch(role_prefix,subject):return ''
    useful=[w for w in nouns(subject) if not is_attribute(w) and w not in META]
    return subject if useful else ''


def scope_hint(query, state):
    """Return property/current, alternative/broaden, list/overview, or new topic.

    Entity words are extracted from the user's sentence and matched against
    the current discussion. No competition/scholarship/library names are coded.
    """
    query = clean_user_query(query)
    named=explicit_subject(query)
    if named and query_analysis.canonicalize(named)!=query_analysis.canonicalize(category(state)):
        normalized=query_analysis.canonicalize(named)
        matches=[item['key'] for item in state.get('items',[]) if item.get('available',True)
                 and normalized in query_analysis.canonicalize(item['title'])]
        if len(matches)==1:
            return {'intent':'current','query':query,'named_keys':matches}
        return {'intent':'new_topic','query':query}
    match = ALTERNATIVE.search(query)
    mode = 'broaden'
    if not match:
        match = LIST.search(query)
        mode = 'overview'
    if match:
        subject = head(match['tail'])
        if is_attribute(subject):
            return {'intent':'current', 'query':query}
        if not subject or subject in META:
            subject = category(state)
        context = query_analysis.canonicalize(state.get('topic_query','')+' '+ ' '.join(i['title'] for i in state.get('items',[]))+' '+state.get('search_topic',''))
        if subject and subject not in context:
            return {'intent':'new_topic','query':query}
        if subject:
            # Resolve the reference without changing the user's task. In
            # particular, a recommendation must not become a generic overview.
            return {'intent':mode,'topic':subject,'query':query}
    if BARE_ALTERNATIVE.search(query):
        subject = category(state)
        if subject:
            return {'intent':'broaden','topic':subject,'query':query+'（同类事项：'+subject+'）'}
    if not named and re.search(r'人数|数量|上限|下限|最多|最少|几人|几个人',query):
        return {'intent':'current','query':query}
    return None


def has_new_subject(query, state):
    text = query
    for pattern in query_analysis.AUDIENCES.values():
        text = pattern.sub(' ', text)
    subject = category(state)
    asked = {w for w in nouns(text) if not is_attribute(w) and w not in META}
    context = set(nouns(state.get('topic_query','')+' '+' '.join(i['title'] for i in state.get('items',[]))))
    specific = asked - {subject}
    if specific:
        return not bool(specific.intersection(context))
    return bool(asked and not asked.intersection(context))


def exclusion_items(state, keys):
    known = {i['key']:i for i in state.get('items', [])}
    previous = state.get('excluded_items', [])
    selected = [known[k] for k in keys if k in known and known[k].get('available',True)]
    values = {i['document_id']:i for i in previous + selected}
    return list(values.values())[-8:]


def excluded_document_ids(documents, items, topic):
    """Exclude current identities and same-subject notices, before ranking.

    Only server-derived source titles/IDs are accepted here. Shared category
    nouns alone cannot exclude another subject.
    """
    ids = {i['document_id'] for i in items}
    result = set(ids)
    for item in items:
        original = documents.get(item['document_id'])
        title = query_analysis.canonicalize(original['title'] if original else item['title'])
        anchors = [w for w in nouns(title) if not is_attribute(w) and w not in META and w != topic]
        anchors += re.findall(r'[“「『"]([^”」』"]{2,24})[”」』"]', title)
        exact = re.sub(r'\s+', '', title)
        for did, doc in documents.items():
            candidate = query_analysis.canonicalize(doc['title'])
            same_body = original and doc.get('body') and doc.get('body') == original.get('body')
            if (same_body or (anchors and exact and exact in re.sub(r'\s+','',candidate))
                    or (anchors and all(w in candidate for w in anchors))):
                result.add(did)
    return result
