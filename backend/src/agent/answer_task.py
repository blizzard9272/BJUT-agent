"""Question roles and direct source support; no business-topic catalogue."""
from __future__ import annotations

import re
from agent import query_analysis

ACTION = re.compile(r'报名|申请|预约|选课|办理|参加|参与|参赛')
RECOMMEND = re.compile(r'推荐(?!信|函|表|人)|值得|适合|合适|换一批|再来一批|再推荐|选哪些')
COMPLETE = re.compile(r'完整|全部|所有|逐项|逐一|一一')
FACETS = {
    'hours': re.compile(r'开放时间|开馆|闭馆|开门|关门|开放时段|几点开|几点关'),
    'time': re.compile(r'时间|日期|何时|什么时候|几号|哪天|截止|起止'),
    'procedure': re.compile(r'怎么|如何|方式|流程|步骤|渠道|入口'),
    'requirements': re.compile(r'要求|资格|条件|限制|能否|可否|是否|能.*参加|人数|数量|上限|下限|最多|最少|几人|几个人'),
    'materials': re.compile(r'材料|作品|文件|证件|证明|推荐信|推荐函|申请表|登记表|成绩单'),
    'contact': re.compile(r'联系|电话|邮箱'),
    'location': re.compile(r'地点|地址|哪里|在哪'),
}
SUPPORT = {
    'hours': re.compile(r'开闭馆|开馆|闭馆|开门|关门|开放(?:时间|时段|安排)|服务时间|'
                        r'(?:周[一二三四五六日天]|星期[一二三四五六日天]|每日|每天)[^。\n]{0,45}\d{1,2}[:：]\d{2}'),
    'time': re.compile(r'时间|截止|截至|日期|\d{1,2}[月./-]\d{1,2}|\d{1,2}[:：]\d{2}'),
    'procedure': re.compile(r'通过|登录|扫描|扫码|提交|填写|登记|进入|点击|办理|先.{0,30}再'),
    'requirements': re.compile(r'仅限|仅面向|对象|资格|条件|要求|须|必须|不得|不能|需|[2-9]人|[一二三四]年级'),
    'materials': re.compile(r'材料|作品|文件|证件|证明|报告|视频|PPT|演示文稿'),
    'contact': re.compile(r'联系|电话|邮箱|[\w.-]+@[\w.-]+'),
    'location': re.compile(r'地点|地址|位于|校区|楼|室'),
}
PROPERTY_WORDS = set('开放 开馆 闭馆 开门 关门 开放时间 时段 安排 几点 申请材料 选课材料'.split())
REPORT = re.compile(r'顺利(?:举办|召开|开展)|成功(?:举办|召开|开展)|圆满(?:举办|结束|落幕)|'
                    r'活动回顾|工作总结|获奖喜报|报道|表彰')
NOISE = re.compile(r'^(?:上一篇|下一篇|首次发布时间|最新发布时间|阅读人数|收录时间|发布部门)')


def candidate_unknowns(task, values):
    # Per-document review cannot assess the coverage of all other candidates.
    # The retrieval pipeline reports that collection-level limitation once.
    if task['objective'] not in {'recommend','list'}:return values
    return [v for v in values if not re.search(r'其他|其它|其余|别的|更多|完整|全部|目录|清单',v)]


def missing_specific_material(task, group):
    """A named material cannot be ruled optional merely because it is absent.

    A single missing requested field has no positive answer to preserve. Do
    not apply this to broad requirements or multi-field questions; those can
    still have independently answerable parts. Absence means unverified.
    """
    item=task.get('specific_item','')
    if not item or 'materials' not in task['facets'] or re.search(r'和|与|以及|、|或',item):return ''
    def canonical(text):return re.sub(r'\s+','',text).replace('推荐函','推荐信')
    return item if not any(canonical(item) in canonical(row['excerpt']) for row in group) else ''


def plan(query):
    # Quoted source titles identify the subject, not the current information
    # need. A title containing “报名” must not override a question about awards.
    question=re.sub(r'《[^》]+》',' ',query)
    facets=[name for name,pattern in FACETS.items() if pattern.search(question)]
    if 'hours' in facets and 'time' in facets:facets.remove('time')
    recommend=bool(RECOMMEND.search(question))
    list_request=bool(re.search(r'有哪些|哪几|哪些|其他|其它|别的|什么|有啥|啥',question))
    # “能参加什么…” asks for candidates; “能否参加…” asks eligibility.
    # Do not let a broad “能…参加” property hint change the former to detail.
    if (list_request and set(facets)<= {'requirements'}
            and not re.search(r'要求|资格|条件|限制|能否|可否|是否',question)):
        facets=[]
    objective=('recommend' if recommend else 'detail' if facets else 'list' if list_request else 'overview')
    action=ACTION.search(question)
    item=re.search(r'(?:是否需要|需要|要不要|需不需要)([^？?，,。]{1,18}?)(?:吗|么|？|\?|$)',question)
    specific_item=re.sub(r'^(?:提交|提供|携带|准备)','',item[1]) if item else ''
    if re.search(r'哪些|什么|其他|其它|别的',specific_item):specific_item=''
    return {'objective':objective,'facets':facets,'action':action[0] if action else '',
            'specific_item':specific_item,
            'complete_requested':bool(COMPLETE.search(question)),
            'actionable':bool(action and (recommend or (list_request and not facets))),
            'subject_terms':sorted(set(query_analysis.analyze_query(query)['topic_terms'])-PROPERTY_WORDS)}


def units(body):
    # Navigation and collection metadata cannot establish application steps or
    # opening hours. Each returned unit is still an exact substring of source.
    body=re.split(r'(?:上一篇|下一篇)\s*[:：]',body,maxsplit=1)[0]
    clean='\n'.join(line for line in body.splitlines() if not NOISE.match(line.strip()))
    return [s.strip() for s in re.split(r'\n\s*\n|\n|(?<=[。；])',clean) if s.strip()]


def source_support(task, title, body):
    subject=set(task['subject_terms'])
    title_terms=query_analysis.lexical_terms(title)
    named=bool(subject) and len(subject & title_terms)/len(subject)>=.6
    parts=units(body)
    windows=[p+(' '+parts[i+1] if i+1<len(parts) else '') for i,p in enumerate(parts)]
    if 'hours' in task['facets']:
        direct=any(SUPPORT['hours'].search(p) and (named or subject.issubset(query_analysis.lexical_terms(p))) for p in windows)
        if not direct:return {'accepted':False,'reason':'requested_property_not_supported','purpose':'other'}
    application=any(re.search(r'报名|申请|预约|选课|办理',p) and
                    re.search(r'时间|截止|截至|须|需|(?:^|[，。；：:\s])请|通过|登录|扫码|扫描|提交|登记|入口|平台|https?://',p)
                    and not REPORT.search(p) for p in parts if not p==title.strip())
    report=bool(REPORT.search(title))
    active_notice=any(re.search(r'(?:报名|申请|预约|选课|办理)(?:时间|方式|入口|材料|条件|截止)|即日起|现可|欢迎.{0,12}(?:报名|申请)',p)
                      and not REPORT.search(p) for p in parts)
    if task['actionable'] and report and not (application and active_notice):
        return {'accepted':False,'reason':'report_without_application_evidence','purpose':'report'}
    return {'accepted':True,'reason':'','purpose':'application' if application else 'report' if report else 'other'}


def source_quotes(group, task):
    """Rare detail-only recovery: cite exact positive facts, never a new summary.

    A failed generative answer is not reused. The bounded quotations remain
    subject to ordinary read/version/citation validation downstream.
    """
    if task['objective']!='detail' or not task['facets'] or task['complete_requested']:return []
    if task['specific_item'] and not any(task['specific_item'] in row['excerpt'] for row in group):return []
    subject=set(task['subject_terms'])
    if not subject or not any(len(subject & query_analysis.lexical_terms(r['title']))/len(subject)>=.6 for r in group):return []
    facts=[];seen=set();size=0
    for row in group:
        for part in units(row['excerpt']):
            if (part in seen or part==row['title'].strip() or len(part)>280
                    or re.search(r'发布时间|阅读人数',part)):
                continue
            # Headings without actual facts are not answers.
            if not re.search(r'\d|仅限|仅面向|须|必须|通过|登录|提交|扫描|扫码|准备|不[得能]|开放|开馆|闭馆',part):continue
            if not any(SUPPORT[name].search(part) for name in task['facets']):continue
            if size+len(part)>550:continue
            facts.append({'text':part,'key':row['key']});seen.add(part);size+=len(part)
            if len(facts)==4:return facts
    return facts
