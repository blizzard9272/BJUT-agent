"""Business regressions: preserve tasks, read dependencies, and cite partial facts."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import pytest

HOME=Path(__file__).resolve().parents[1]
from agent import answer_task
from conversations import conversation_intent
from conversations import conversation_memory
from agent import grounded_qa as qa
from agent import query_analysis


@pytest.mark.parametrize('query,objective,facet',[
    ('还有没有什么其他的竞赛值得报名？','recommend',None),
    ('还有其他奖学金值得申请吗？','recommend',None),
    ('帮我推荐可以选的课程','recommend',None),
    ('图书馆开放时间是什么？','detail','hours'),
    ('它怎么报名？','detail','procedure'),
    ('还有什么报名要求？','detail','requirements'),
    ('本科生目前能参加什么赛事？','list',None),
    ('需要推荐信吗？','detail','materials'),
])
def test_task_roles_do_not_depend_on_one_business_subject(query,objective,facet):
    plan=answer_task.plan(query)
    assert plan['objective']==objective
    if facet:assert facet in plan['facets']


def test_broad_followup_preserves_recommendation_and_explicit_conditions():
    previous={**conversation_memory.empty_state(),'topic_query':'机器人竞赛报名时间',
              'items':[{'key':'d1','document_id':1,'title':'机器人竞赛报名通知'}],'focus_keys':['d1']}
    question='还有没有什么其他的竞赛值得报名？'
    result=conversation_memory.enforce(question,previous,{'relation':'clarify','query':'','focus_keys':[],'clarification':'哪些？'})
    assert '值得报名' in result['query'] and '请介绍' not in result['query']
    assert result['exclude_keys']==['d1'] and result['focus_keys']==[]


def test_short_precise_followup_reads_separate_dates_eligibility_and_materials():
    body='合成通知\n\n一、报名要求\n仅限一年级学生。\n\n二、报名安排\n先加入课堂，再通过小程序登记。\n\n三、日程\n报名时间2026.11.2-2026.11.13。\n\n四、材料\n须提交PPT和视频。'
    assert qa.select_sections(body,'还有什么报名要求？')==[(body,'whole_document',True)]


def test_long_question_reads_more_than_two_related_sections_within_budget():
    body=('一、背景\n'+'背景内容。'*850+'\n\n二、报名资格\n仅限一年级。\n\n'
          '三、报名方式\n须通过平台报名。\n\n四、报名时间\n报名时间2026.11.2-2026.11.13。\n\n'
          '五、其他\n'+'历史内容。'*850)
    selected=qa.select_sections(body,'报名要求和报名时间？')
    assert len(selected)==3
    assert all(scope=='complete_related_sections' and not whole for _,scope,whole in selected)
    assert sum(len(text) for text,_,_ in selected)<=qa.MAX_SECTION_CHARS


def test_open_day_and_a_meeting_at_a_library_do_not_answer_opening_hours():
    docs={1:{'id':1,'title':'校园开放日圆满举办','body':'开放日带领同学参观图书馆，参观区域向校友开放。'},
          2:{'id':2,'title':'校友返校活动','body':'图书馆报告厅召开会议，向校友开放。'},
          3:{'id':3,'title':'图书馆开放安排','body':'图书馆开放时间：周一至周五8:00—22:00。'}}
    rows=[{'id':k,'document_id':k,'body':v['body']} for k,v in docs.items()]
    ranked,meta=qa.rank_documents('我想了解图书馆的开放时间',docs,rows)
    assert [r[3]['id'] for r in ranked]==[3]
    assert {r['document_id'] for r in meta['rejected_candidates']}=={1,2}
    ranked,meta=qa.rank_documents('我想了解图书馆的开放时间',{k:v for k,v in docs.items() if k!=3},rows[:2])
    assert ranked==[] and not meta['selected']


def test_recommendation_prefers_actionable_notices_and_excludes_past_reports():
    docs={1:{'id':1,'title':'合成竞赛报名通知','body':'合成竞赛报名时间：2026年11月2日至2026年11月13日。通过平台报名。'},
          2:{'id':2,'title':'合成竞赛决赛顺利举办','body':'合成竞赛活动圆满结束，同学们表现出色。'},
          3:{'id':3,'title':'合成竞赛往届报名通知','body':'合成竞赛报名时间：2025年11月2日至2025年11月13日。'}}
    rows=[{'id':k,'document_id':k,'body':v['body']} for k,v in docs.items()]
    frame=query_analysis.analyze_query('还有其他竞赛值得报名吗？',as_of=__import__('datetime').date(2026,10,27))
    ranked,meta=qa.rank_documents(frame['original_query'],docs,rows,conditions=frame)
    assert [r[3]['id'] for r in ranked]==[1]
    assert {r['reason'] for r in meta['rejected_candidates']}=={'report_without_application_evidence','application_ended'}
    # A user explicitly asking to summarize a report still gets that report.
    ranked,_=qa.rank_documents('介绍《合成竞赛决赛顺利举办》',docs,rows)
    assert [r[3]['id'] for r in ranked]==[2]


def test_article_navigation_cannot_supply_application_evidence_for_a_report():
    task=answer_task.plan('还有哪些活动值得申请？')
    value=answer_task.source_support(task,'合成活动成功举办',
        '合成活动成功举办。\n\n上一篇：合成奖励申请通知\n申请时间2026年11月1日至11月30日。')
    assert not value['accepted']


def test_registration_from_today_dash_deadline_uses_verified_publication_date():
    from datetime import date
    dates=query_analysis.date_evidence('报名时间：即日起—2026年12月31日。',
        '2027年合成活动',as_of=date(2026,10,27),published_at='2026-10-21')
    assert dates['availability']=='registration_open'
    assert dates['facts'][0]['start']=='2026-10-21'


def flow(answer):
    class Flow:
        def model(self,state,key,*args,**kw):
            value=json.loads(json.dumps(answer))
            if ':document:' in key:value.pop('assessment',None)
            return SimpleNamespace(content=json.dumps(value,ensure_ascii=False))
    return Flow()


def state(query,body='合成活动仅限一年级学生；须先登记再提交申请。'):
    return {'query':query,'evidence':[{'key':'L1','document_id':1,'title':'合成活动通知',
            'excerpt':body,'parent_complete':True}],'format_calls':0}


def test_supported_partial_answer_survives_an_unknown_field_without_claiming_completeness():
    answer={'paragraphs':[{'text':'仅限一年级学生，须先登记再提交申请。','citations':['L1']}],
            'unknowns':['是否需要推荐信'],
            'assessment':{'relevant':True,'evidence_sufficient':False,'supported':True,
                          'essential_coverage':True,'issues':['推荐信'],'scope':'partial'}}
    s=state('合成活动有哪些申请要求？')
    qa.generate(flow(answer),s,'')
    result=json.loads(s['answer'])
    assert result['paragraphs'] and result['unknowns']
    assert s['answer_checks'][0]['answer_scope']=='partial'


def test_unverified_absence_does_not_remove_a_separate_verified_qualification():
    group=[{'excerpt':'仅限一年级学生。报名截止2026年11月13日。'}]
    value={'paragraphs':[{'text':'仅限一年级学生，原文未说明报名截止日期。','citations':['L1']}],'unknowns':[]}
    cleaned,n=qa.remove_unverified_gaps(group,value)
    assert n==1 and '仅限一年级学生' in cleaned['paragraphs'][0]['text']
    assert '未说明' not in cleaned['paragraphs'][0]['text']


def test_failed_review_can_only_fall_back_to_exact_relevant_source_not_failed_prose():
    answer={'paragraphs':[{'text':'合成活动没有资格要求。','citations':['L1']}],'unknowns':['申请要求'],
            'assessment':{'relevant':True,'evidence_sufficient':False,'supported':False,
                          'essential_coverage':False,'issues':['错误内容'],'scope':'none'}}
    s=state('合成活动还有什么申请要求？')
    qa.generate(flow(answer),s,'')
    result=json.loads(s['answer'])
    assert result['paragraphs'] and '没有资格要求' not in result['paragraphs'][0]['text']
    assert '仅限一年级学生' in result['paragraphs'][0]['text']
    assert s['answer_checks'][0]['method']=='bounded_source_quote_fallback'


def test_unknown_specific_material_does_not_fall_back_to_different_known_materials():
    group=[{'key':'L1','title':'合成活动申请通知','excerpt':'须提交申请表QC-173。'}]
    assert answer_task.source_quotes(group,answer_task.plan('合成活动需要推荐信吗？'))==[]


def test_missing_named_material_cannot_be_inferred_optional_or_replaced_by_other_fields():
    class NoModel:
        def model(self,*_,**__):raise AssertionError('No inference without direct evidence of the requested material')
    s=state('合成活动需要推荐信吗？','合成活动仅限一年级，须提交申请表QC-173。')
    qa.generate(NoModel(),s,'')
    answer=json.loads(s['answer'])
    assert answer['paragraphs']==[] and '不能把未列出理解为不需要' in answer['unknowns'][0]
    assert s['answer_checks'][0]['method']=='requested_material_evidence_gate'
    assert s['format_calls']==0


def test_named_material_gate_accepts_explicit_negative_and_ordinary_synonym():
    task=answer_task.plan('需要推荐信吗？')
    assert answer_task.missing_specific_material(task,[{'excerpt':'无需提交推荐函。'}])==''
    assert answer_task.missing_specific_material(answer_task.plan('需要推荐信和成绩单吗？'),[{'excerpt':'须提交成绩单。'}])==''


def test_complete_request_does_not_turn_a_failed_review_into_a_complete_list():
    answer={'paragraphs':[{'text':'只写了一项。','citations':['L1']}],'unknowns':[],
            'assessment':{'relevant':True,'evidence_sufficient':False,'supported':True,
                          'essential_coverage':False,'issues':['遗漏'],'scope':'partial'}}
    s=state('完整列出合成活动的所有申请要求')
    qa.generate(flow(answer),s,'')
    assert json.loads(s['answer'])['paragraphs']==[]


def test_single_recommended_item_keeps_its_name_even_without_other_surviving_items():
    answer={'paragraphs':[{'text':'仅限一年级，可按通知准备申请。','citations':['L1']}],'unknowns':[],
            'assessment':{'relevant':True,'evidence_sufficient':True,'supported':True,
                          'essential_coverage':True,'issues':[],'scope':'complete'}}
    s=state('还有其他活动值得申请吗？')
    qa.generate(flow(answer),s,'')
    assert '**合成活动通知**' in json.loads(s['answer'])['paragraphs'][0]['text']


def test_candidate_review_does_not_duplicate_global_collection_unknowns():
    task=answer_task.plan('还有其他活动值得报名吗？')
    assert answer_task.candidate_unknowns(task,['其他活动的完整目录','报名开始时间'])==['报名开始时间']
    assert answer_task.candidate_unknowns(answer_task.plan('活动有哪些要求？'),['其他材料'])==['其他材料']
