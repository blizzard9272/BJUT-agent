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
CONVERSATIONAL.update('还有 其他 其它 别的 有没有 没有 值得 推荐 合适 适合 了解 想想 我想 一些 同类 事项 换一批 再来一批'.split())
# Audience is one question dimension, not a literal phrase the source must repeat.
# These labels describe who a notice is for; the matching clause below decides
# whether a document actually excludes the asker.
ROLE_WORDS = {
    'student': ('学生', '本科生', '研究生', '在校生', '同学'),
    'counselor': ('辅导员', '班主任', '学生工作', '学工'),
    'teacher': ('教师', '老师', '专任教师'),
    'staff': ('教职工', '职工', '行政人员', '管理人员'),
}
ELIGIBILITY = re.compile(r'(?:仅限|仅限于|限|面向|参加对象|参赛对象|报名对象|参加人员|参赛人员|'
                         r'报名资格|参赛资格|申请资格|资格要求)[^。；\n]{0,60}')
# A real scope statement lives in a dedicated section such as 参训对象/参赛对象.
# A stray phrase like "面向青年学生开展宣传教育" describes a skill, not who may
# apply, so the section form is what may exclude the asker.
AUDIENCE_SECTION = re.compile(r'(?:参训对象|参加对象|参赛对象|报名对象|活动对象|参与对象|面向对象|'
                              r'适用对象|参赛资格|报名资格|参加资格|参加人员|参赛人员|参与人员|'
                              r'活动范围)[：:\s]*([^。\n]{0,200})')
EXCLUSIVE = re.compile(r'(?:仅限|仅限于|限)([^。；\n]{0,60})')
# Portal titles carry the audience in a bracketed prefix, for example
# 【本科生科技竞赛】 or 【本科/研究生竞赛】. That prefix is the notice's own
# statement of who it is for, so it counts as an eligibility declaration.
BRACKET = re.compile(r'【[^】]{1,40}】|\[[^\]]{1,40}\]')
STAFF_ROLES = {'counselor', 'teacher', 'staff'}


def role_labels(text):
    return {name for name, words in ROLE_WORDS.items() if any(word in text for word in words)}


def eligibility_roles(text):
    """Roles named by the source's own scope section or an exclusive phrase."""
    found = set()
    for pattern in (AUDIENCE_SECTION, EXCLUSIVE):
        for match in pattern.finditer(text):
            found |= role_labels(match.group(1))
    return found


def declared_roles(text, *, title=False):
    found = eligibility_roles(text)
    if title:
        for segment in BRACKET.findall(text):
            found |= role_labels(segment)
    return found


def audience_match(query, title, body=''):
    """True when the source names the group the question is asking about.

    This is a ranking signal, not a permission: a notice that never names the
    asker stays retrievable and the answer states its literal scope.
    """
    want = role_labels(query)
    if not want:
        return False
    return bool(want & (declared_roles(title, title=True) | eligibility_roles(body)))


def role_conflict(query, title, body=''):
    """Only the source's own scope statement can prove it excludes the asker.

    A notice that never states a scope stays eligible (the reader reports the
    literal text); a section restricted to a disjoint group is excluded.
    """
    want = role_labels(query)
    have = declared_roles(title, title=True) | eligibility_roles(body)
    if not want or not have:
        return False
    if 'staff' in have:
        # 教职工 is the parent of 辅导员/教师; a staff-wide notice covers them.
        return False
    return not (want & have)


def today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def canonicalize(text):
    return re.sub(r'比赛|赛事|大赛', '竞赛', text)


def lexical_terms(text):
    return set(lexical_tokens(text))


def lexical_tokens(text):
    from retrieval.search import tokens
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
        date_spans=[match.span() for match in DATE.finditer(paragraph)]
        ranges=[match for match in ranges if not any(
            start<=match.start() and match.end()<=end for start,end in date_spans)]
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
                    deadline=bool(re.search(r'截止|截至|最晚|之前|前|至',prefix[-30:]+tail)
                                  or (phase=='registration' and re.search(r'即日起\s*[—–~～-]\s*$',prefix[-15:])))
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


TENTATIVE = re.compile(r'拟定|暂定|计划|预计|拟于|初定|暂拟')
COARSE_DATE = re.compile(r'(?:(?P<year>20\d{2})年)?(?P<month>\d{1,2})月(?P<period>上旬|中旬|下旬|初|中|末|底)')


def dated_clauses(text):
    """Associate a date with its own action and modality, not a nearby date."""
    for clause in re.split(r'[。；;\n]',text):
        if re.search(r'发布时间|收录时间|阅读人数',clause):continue
        matches=sorted([*DATE.finditer(clause),*COARSE_DATE.finditer(clause)],key=lambda m:m.start())
        for match in matches:
            if re.match(r'\s*(?:人|队|组|项|年级|级|届|%)',clause[match.end():]):continue
            before=clause[:match.start()]
            # A comma can separate event and application facts sharing a date.
            local=before[max(before.rfind('，'),before.rfind(','))+1:]
            after=re.split(r'[，,]',clause[match.end():],maxsplit=1)[0]
            found=[(m.end(),phase) for phase,pattern in PHASES.items() for m in pattern.finditer(local)]
            if found:phase=max(found)[1]
            else:
                found=[(m.start(),phase) for phase,pattern in PHASES.items() for m in pattern.finditer(after)]
                phase=min(found)[1] if found else None
            period=match['period'] if match.re is COARSE_DATE else None
            day=({'初':'early','上旬':'early','中':'mid','中旬':'mid','末':'late','底':'late','下旬':'late'}[period]
                 if period else int(match['day']))
            yield {'month':int(match['month']),'day':day,
                   'year':int(match['year']) if match['year'] else None,'phase':phase,
                   'tentative':bool(TENTATIVE.search(local) or TENTATIVE.search(after[:8])),
                   'quote':clause.strip()}


def date_certainty_warnings(evidence, paragraphs):
    source=[fact for row in evidence for fact in dated_clauses(row['excerpt'])]
    claims=list(dated_clauses('\n'.join(p.get('text','') for p in paragraphs)))
    warnings=[]
    for claim in claims:
        matching=[fact for fact in source if (fact['month'],fact['day'])==(claim['month'],claim['day'])
                  and (not fact['year'] or not claim['year'] or fact['year']==claim['year'])
                  and (not fact['phase'] or not claim['phase'] or fact['phase']==claim['phase'])]
        if matching and all(f['tentative'] for f in matching) and not claim['tentative']:
            warnings.append('保留这条日期事实原文的拟定/暂定/计划口径，不能强化为已确定：'+matching[0]['quote'])
    return list(dict.fromkeys(warnings))


def participant_limits(text):
    text=re.sub(r'[*_`]','',text)
    result=[]
    roles=re.compile(r'指导教师|指导老师|教师|老师|学生|队员|成员|每队|每组|团队|人数')
    for clause in re.split(r'[。；;，,\n]',text):
        for match in re.finditer(r'(不超过|不得超过|至多|最多|不高于|不少于|至少|不低于|上限(?:为|是)?|下限(?:为|是)?)\s*[：:]?\s*('+NUMBER+r')\s*(?:人|名|位)',clause):
            actors=list(roles.finditer(clause[:match.start()]))
            specific=[m for m in actors if m[0]!='人数']
            if not (specific or actors):continue
            actor=(specific or actors)[-1][0]
            role='instructor' if re.search(r'教师|老师',actor) else 'team'
            kind='minimum' if match[1] in {'不少于','至少','不低于'} or match[1].startswith('下限') else 'maximum'
            value=number_value(match[2])
            if value is not None:result.append({'role':role,'kind':kind,'value':value,'quote':clause.strip()})
    return result


def answer_integrity_warnings(evidence, paragraphs):
    """Check asserted constraints, without requiring every source detail."""
    text='\n'.join(p.get('text','') for p in paragraphs).strip()
    problems=[]
    tail=re.sub(r'[。；;，,：:\s”"）)]*$','',text)
    if re.search(r'(?:不超过|不得超过|不少于|不低于|不高于|至少|至多|最多|最少|须提交|需提交|分别为|截止至|不晚于|上限(?:为|是)?|下限(?:为|是)?)$',tail):
        problems.append('回答在条件或数量中间结束，必须写完该事实，不能输出半句。')
    wanted=[f for row in evidence for f in participant_limits(row['excerpt'])]
    for claim in participant_limits(text):
        matching=[f for f in wanted if (f['role'],f['kind'])==(claim['role'],claim['kind'])]
        if matching and not any(f['value']==claim['value'] for f in matching):
            problems.append('保留已写出的同一人员角色及人数上下限，不能把学生和指导教师的限制混用：'+matching[0]['quote'])
    return list(dict.fromkeys(problems))


def safe_rewrite(original, rewritten):
    """Bounded lexical fallback, retaining unknown topic anchors and conditions."""
    if not rewritten or len(rewritten)>1000:return False
    old=analyze_query(original);new=analyze_query(rewritten)
    if not set(old['topic_terms']).issubset(new['topic_terms']):return False
    if not set(old['explicit_years']).issubset(new['explicit_years']):return False
    if re.search(r'不|非|仅|只',original):return False
    return all(title in rewritten for title in re.findall(r'《([^》]+)》',original))
