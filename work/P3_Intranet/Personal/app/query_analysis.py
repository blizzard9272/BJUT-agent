"""Local query roles and date evidence; no model or network operations."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import re

RELATIVE_TIME = re.compile(r'现阶段|当前|目前|现在|现今|当下|眼下|近期|最近|近来|这(?:一)?段时间|这几天|这(?:一)?阵子|这时候')
REGISTRATION_PHASE = re.compile(r'正在报名|还在报名|报名中|已开放报名|即将报名')
QUESTION_WORDS = re.compile(r'哪些类型|哪(?:些|几(?:个|项|种|类)|个|项|种|类)|有啥|什么')
AUDIENCES = {
    '本科生': re.compile(r'本科(?:在校|在读)?(?:学生|生|同学)?'),
    '研究生': re.compile(r'研究生|硕士生|博士生'),
    '教师': re.compile(r'教职工|教师'),
}
# Lexical equivalents, applied symmetrically to queries AND source text.
# This is vocabulary, not a document/competition-specific answer or whitelist.
COMPETITION = re.compile(r'竞赛|比赛|赛事|大赛')
CONVERSATIONAL = set('请 请你 请帮 帮我 告诉 我 一下 相关 信息 介绍 概况 概览 总结 主要 内容 可以 参与 参加 哪些 什么 需要 怎么 如何 是否 多少 时候 时间 本科生 学生 通知 报名 要求 方式 详细 全部 完整 奖项 资格 答辩 作品 联系 有什么 有啥 都有 能够 能不能 可不可以 看看 说说 讲讲'.split())


def today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def canonicalize(text):
    return re.sub(r'比赛|赛事|大赛', '竞赛', text)


def lexical_terms(text):
    return set(lexical_tokens(text))


def lexical_tokens(text):
    from retrieval import tokens
    result=tokens(canonicalize(text))
    if COMPETITION.search(text) and '竞赛' not in result: result.append('竞赛')
    return result


def analyze_query(query, *, as_of=None):
    temporal=[]; audiences=[]; pieces=[]
    only_open=bool(re.search(r'正在报名|还在报名|报名中|已开放报名',query))
    for part in re.split(r'(《[^》]+》)',query):
        if part.startswith('《') and part.endswith('》'):
            pieces.append(part);continue
        temporal.extend(RELATIVE_TIME.findall(part))
        temporal.extend(REGISTRATION_PHASE.findall(part))
        part=RELATIVE_TIME.sub(' ',part)
        part=REGISTRATION_PHASE.sub(' ',part)
        part=QUESTION_WORDS.sub(' ',part)
        for label,pattern in AUDIENCES.items():
            if pattern.search(part): audiences.append(label)
            part=pattern.sub(' ',part)
        pieces.append(part)
    topic=' '.join(pieces)
    return {'topic_terms':sorted(lexical_terms(topic)-CONVERSATIONAL),
            'audiences':list(dict.fromkeys(audiences)),
            'relative_time':list(dict.fromkeys(temporal)),
            'registration_phase':'open_only' if only_open else 'unspecified',
            'as_of':(as_of or today()).isoformat(),
            'explicit_years':list(dict.fromkeys(re.findall(r'20\d{2}',query))),
            'original_query':query}


def audience_support(frame, text):
    """A ranking hint, not an eligibility ruling; original evidence stays binding."""
    if '本科生' in frame['audiences']:
        if len(frame['audiences'])==1 and re.search(r'仅(?:限|面向).{0,12}(?:研究生|硕士生|博士生|教职工|教师)',text) and '本科' not in text:
            return -1
        if '本科' in text:return 2
        if re.search(r'大学生|在校生|学生',text):return 1
    return 0


DATE = re.compile(r'(?:(?P<year>20\d{2})\s*[年./-]\s*)?(?P<month>\d{1,2})\s*[月./-]\s*(?P<day>\d{1,2})\s*日?')
RANGE = re.compile(r'(?:(?P<sy>20\d{2})\s*[年./-]\s*)?(?P<sm>\d{1,2})\s*[月./-]\s*(?P<sd>\d{1,2})\s*日?\s*(?:至|到|[-—–~～])\s*(?:(?P<ey>20\d{2})\s*[年./-]\s*)?(?:(?P<em>\d{1,2})\s*[月./-]\s*)?(?P<ed>\d{1,2})\s*日?')
PHASES = {'registration':re.compile(r'报名|报考|注册|申报|预约'),
          'submission':re.compile(r'提交|交作品|交材料'),
          'grouping':re.compile(r'分组|编组|组别安排'),
          'presentation':re.compile(r'答辩'),
          'review':re.compile(r'评审|评比|评选|评议'),
          'event':re.compile(r'举行|举办|开赛|召开|会议时间|活动时间|讲座时间|比赛时间|竞赛时间|报告时间')}


def date_evidence(text, title='', *, as_of=None, published_at=None):
    """Date facts must be traceable to a source quote, never publication dates.

    A future deadline without a start does NOT prove registration is open.
    Missing years remain unknown. An event-title year is not necessarily the
    registration year (e.g. next year's event recruiting this year).
    """
    reference=as_of or today()
    try:published=date.fromisoformat(str(published_at)[:10]) if published_at else None
    except ValueError:published=None
    facts=[]
    for paragraph in re.split(r'\n\s*\n',text):
        if not paragraph.strip():continue
        ranges=list(RANGE.finditer(paragraph))
        singles=[m for m in DATE.finditer(paragraph) if not any(r.start()<=m.start()<r.end() for r in ranges)]
        for match in sorted(ranges+singles,key=lambda m:m.start()):
            # "2-3人/3-4年级" and similar numeric requirements are not dates.
            if re.match(r'\s*(?:人|队|组|项|年级|级|届|%|％|倍|个|版|元)',paragraph[match.end():]):continue
            line_start=paragraph.rfind('\n',0,match.start())+1
            line_end=paragraph.find('\n',match.end());line_end=len(paragraph) if line_end<0 else line_end
            line=paragraph[line_start:line_end]
            if re.search(r'发布时间|收录时间|阅读人数|更新日期',line):continue
            prefix=paragraph[max(0,match.start()-70):match.start()]
            candidates=[(m.end(),phase) for phase,pattern in PHASES.items() for m in pattern.finditer(prefix)]
            if not candidates:continue
            phase=max(candidates)[1]
            try:
                if match.re is RANGE:
                    sy=int(match['sy']) if match['sy'] else None
                    ey=int(match['ey']) if match['ey'] else sy
                    start=date(sy,int(match['sm']),int(match['sd'])) if sy else None
                    end=date(ey,int(match['em'] or match['sm']),int(match['ed'])) if ey else None
                    status='unknown' if not start or not end else 'upcoming' if reference<start else 'ended' if reference>end else 'open'
                else:
                    year=int(match['year']) if match['year'] else None
                    point=date(year,int(match['month']),int(match['day'])) if year else None
                    tail=paragraph[match.end():match.end()+8]
                    deadline=bool(re.search(r'截止|截至|最晚|之前|前|至',prefix[-30:]+tail))
                    starts=bool(re.search(r'开始|起始|启动|自|从',prefix[-25:]) or re.match(r'\s*(?:起|开始)',tail))
                    start=None;end=point
                    if not point:status='unknown'
                    elif phase=='registration':
                        status=('ended' if point<reference else 'deadline_not_passed') if deadline else ('upcoming' if point>reference else 'start_passed_end_unconfirmed') if starts else 'unknown'
                        if deadline and '即日起' in prefix[-40:] and published and published<=reference<=point:
                            start=published;status='open'
                    else:status='ended' if point<reference else 'upcoming'
                facts.append({'phase':phase,'start':start.isoformat() if start else None,
                              'end':end.isoformat() if end else None,'status':status,
                              'interval_month_days':[int(match['sm']),int(match['sd']),int(match['em'] or match['sm']),int(match['ed'])] if match.re is RANGE else None,
                              'quote':paragraph[max(0,match.start()-45):min(len(paragraph),match.end()+10)].strip()})
            except ValueError:continue
    registrations=[f for f in facts if f['phase']=='registration']
    statuses={f['status'] for f in registrations}
    availability=('registration_open' if 'open' in statuses else 'registration_upcoming' if 'upcoming' in statuses
                  else 'deadline_not_passed_start_unconfirmed' if 'deadline_not_passed' in statuses
                  else 'registration_ended' if statuses=={'ended'} else 'unknown')
    return {'as_of':reference.isoformat(),'availability':availability,'facts':facts[:12]}


def phase_range_warnings(dates, paragraphs):
    """Check an interval's action, accepting paraphrases rather than prose equality."""
    problems=[]
    for fact in dates['facts']:
        if fact['phase']!='grouping' or not fact['interval_month_days']:continue
        expected=tuple(fact['interval_month_days'])
        matched=[]
        for paragraph in paragraphs:
            text=paragraph.get('text','')
            for match in RANGE.finditer(text):
                actual=(int(match['sm']),int(match['sd']),int(match['em'] or match['sm']),int(match['ed']))
                if actual==expected:
                    a=max(text.rfind('\n',0,match.start()),text.rfind('。',0,match.start()),text.rfind('；',0,match.start()))+1
                    matched.append(text[a:match.end()+24])
        if matched and not any(re.search(r'分组|编组|组别安排|分配.{0,8}小组|小组.{0,6}分配',clause) for clause in matched):
            problems.append('原文日期区间属于分组安排，不能改成实际答辩或评审区间：'+fact['quote'])
    return problems


NUMBER=r'[一二两三四五六七八九十\d]+'
PEOPLE_RANGE=re.compile(r'('+NUMBER+r')\s*(?:[-–—至到~～或])\s*('+NUMBER+r')\s*(?:人|名(?:同学|学生|队员|成员)?)')
TEAM_CONTEXT=re.compile(r'组队|参赛|每队|队伍|队员|每组|人数')


def number_value(text):
    if text.isdigit():return int(text)
    values={'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9,'十':10}
    if text in values:return values[text]
    if '十' in text:
        a,b=text.split('十',1)
        return (values.get(a,1)*10)+values.get(b,0)
    return None


def participant_ranges(text):
    facts=[]
    for match in PEOPLE_RANGE.finditer(text):
        context=text[max(0,match.start()-24):min(len(text),match.end()+24)]
        if not TEAM_CONTEXT.search(context):continue
        values=(number_value(match[1]),number_value(match[2]))
        if None not in values:facts.append({'range':list(values),'quote':context.strip()})
    # Natural paraphrase "两三人组队" expresses the same 2-3-person range.
    for match in re.finditer(r'[两二]三人(?:组队|一组)',text):
        facts.append({'range':[2,3],'quote':match[0]})
    return facts


def missing_participant_ranges(evidence,answer):
    wanted=[fact for row in evidence for fact in participant_ranges(row['excerpt'])]
    obtained={tuple(f['range']) for f in participant_ranges('\n'.join(p.get('text','') for p in answer.get('paragraphs',[])))}
    return [fact for fact in wanted if tuple(fact['range']) not in obtained]


def safe_rewrite(original, rewritten):
    """Bounded lexical fallback, retaining unknown topic anchors and conditions."""
    if not rewritten or len(rewritten)>1000:return False
    old=analyze_query(original);new=analyze_query(rewritten)
    if not set(old['topic_terms']).issubset(new['topic_terms']):return False
    if not set(old['explicit_years']).issubset(new['explicit_years']):return False
    if re.search(r'不|非|仅|只',original):return False
    return all(title in rewritten for title in re.findall(r'《([^》]+)》',original))
