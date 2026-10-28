"""Previously missed acceptance paths, including multi-topic return and facts."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import pytest

HOME=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(HOME/'app'),str(HOME.parents[2]/'backend')]
import conversation_memory as memory
import conversation_intent as intent
import query_analysis as analysis
import grounded_qa as qa


@pytest.mark.parametrize('question',[
    '2027年第十四届合成城市大学生工程实践创新挑战暨第十届全国大学生工程实验能力大赛地区比赛还有什么报名要求？',
    '晨曦奖学金还有什么申请条件？',
    '数据分析课程有哪些选课要求？',
    '《晨曦奖学金申请通知》还有什么材料要求？',
    '青禾资格考试还有什么报名要求？',
])
def test_explicit_name_outranks_an_empty_focus_after_an_unanswered_different_topic(question):
    state={**memory.empty_state(),'topic_query':'图书馆开放时间',
           'pending_question':'还有什么报名要求？','pending_clarification':'请说明事项名称'}
    value=memory.enforce(question,state,{'relation':'clarify','query':'','focus_keys':[],'clarification':'请说明事项名称'})
    assert value['relation']=='new' and value['query']==question and not value['clarification']


def test_bare_attribute_after_unanswered_topic_still_requires_subject():
    state={**memory.empty_state(),'topic_query':'图书馆开放时间'}
    value=memory.enforce('还有什么报名要求？',state,{'relation':'followup','query':'报名要求','focus_keys':[],'clarification':''})
    assert value['relation']=='clarify'


def test_an_explicit_known_name_selects_the_named_item_among_several():
    state={**memory.empty_state(),'topic_query':'奖学金申请',
        'items':[{'key':'d1','document_id':1,'title':'晨曦奖学金申请通知'},
                 {'key':'d2','document_id':2,'title':'星河奖学金申请通知'}]}
    value=memory.enforce('星河奖学金还有什么申请要求？',state,{'relation':'clarify','query':'','focus_keys':[],'clarification':'哪项'})
    assert value['relation']=='followup' and value['focus_keys']==['d2']


@pytest.mark.parametrize('query',['指导老师人数上限是多少？','每队最多几个人？','指导教师的人数上限呢？',
                                 '每队参赛学生人数上限是多少？','本次活动的人数上限是多少？'])
def test_bare_participant_attributes_preserve_the_current_source(query):
    state={**memory.empty_state(),'topic_query':'合成实践活动报名',
        'items':[{'key':'d1','document_id':1,'title':'合成实践活动报名通知'}],'focus_keys':['d1']}
    value=memory.enforce(query,state,{'relation':'new','query':query,'focus_keys':[],'clarification':''})
    assert value['relation']=='followup' and value['focus_keys']==['d1']


def test_another_named_subject_count_does_not_inherit_the_old_activity():
    state={**memory.empty_state(),'topic_query':'合成实践活动报名',
        'items':[{'key':'d1','document_id':1,'title':'合成实践活动报名通知'}],'focus_keys':['d1']}
    value=memory.enforce('星河课程每组最多几个人？',state,{'relation':'followup','query':'活动人数','focus_keys':['d1'],'clarification':''})
    assert value['relation']=='new' and '星河课程' in value['query']


@pytest.mark.parametrize('source,claim',[
    ('竞赛拟定于2026年12月4日举行。','竞赛最终将于2026年12月4日举行。'),
    ('会议暂定于12月4日举办。','会议于12月4日举办。'),
    ('活动计划于2027年4月中旬举办。','活动于2027年4月中旬举办。'),
])
def test_asserted_date_cannot_lose_its_own_tentative_modality(source,claim):
    assert analysis.date_certainty_warnings([{'excerpt':source}],[{'text':claim}])


def test_tentative_event_does_not_make_a_different_phase_tentative():
    source='竞赛拟定于2026年12月4日举行。作品提交时间为2026年11月30日至2026年12月4日。'
    assert analysis.date_certainty_warnings([{'excerpt':source}],[{'text':'作品于2026年12月4日提交。'}])==[]
    assert analysis.date_certainty_warnings([{'excerpt':source}],[{'text':'竞赛计划于2026年12月4日举行。'}])==[]
    assert analysis.date_certainty_warnings([{'excerpt':source}],[{'text':'报名截止11月13日。'}])==[]


def test_a_qualifier_on_another_date_cannot_cover_a_confirmed_claim():
    source='讲座拟定于12月4日举行。会议计划于12月5日召开。'
    assert analysis.date_certainty_warnings([{'excerpt':source}],[{'text':'讲座于12月4日举行，会议计划于12月5日召开。'}])


def test_incomplete_limit_and_swapped_participant_roles_are_rejected():
    source=[{'excerpt':'每队学生不超过4人，指导教师不超过2人。'}]
    assert analysis.answer_integrity_warnings(source,[{'text':'每队不超过4人，指导教师不超过'}])
    assert analysis.answer_integrity_warnings(source,[{'text':'指导老师最多四名。'}])
    assert analysis.answer_integrity_warnings(source,[{'text':'每队至多四人，指导老师最多两名。'}])==[]
    assert analysis.answer_integrity_warnings(source,[{'text':'请在规定时间报名。'}])==[]


def test_participant_limits_accept_upper_bound_paraphrase_and_markdown_numbers():
    source=[{'excerpt':'每队学生不超过4人，指导教师不超过2人。'}]
    value='每队学生人数上限为**4人**，指导教师人数上限：**两名**。'
    limits=analysis.participant_limits(value)
    assert {(x['role'],x['kind'],x['value']) for x in limits}=={('team','maximum',4),('instructor','maximum',2)}
    assert analysis.answer_integrity_warnings(source,[{'text':value}])==[]
    assert analysis.answer_integrity_warnings(source,[{'text':'指导教师人数上限为**四名**。'}])


def test_incomplete_native_review_uses_one_repair_instead_of_leaking_half_sentence():
    calls=[]
    class Flow:
        def model(self,state,key,*_,**__):
            calls.append(key)
            text='每队不超过4人，指导教师不超过2人。' if ':repair:' in key else '每队不超过4人，指导教师不超过'
            value={'paragraphs':[{'text':text,'citations':['L1']}],'unknowns':[]}
            if ':document:' not in key:
                value['assessment']={'relevant':True,'evidence_sufficient':True,'supported':True,'essential_coverage':True,'issues':[],'scope':'complete'}
            return SimpleNamespace(content=json.dumps(value,ensure_ascii=False))
    state={'query':'还有其他活动值得报名吗？','evidence':[{'key':'L1','document_id':1,'title':'合成活动',
           'excerpt':'每队学生不超过4人，指导教师不超过2人。','parent_complete':True}],'format_calls':0}
    qa.generate(Flow(),state,'')
    assert calls==['format:document:0','format:review:0','format:repair:0']
    assert '指导教师不超过2人' in json.loads(state['answer'])['paragraphs'][0]['text']


def test_irreparable_half_sentence_is_never_displayed_as_success():
    class Flow:
        def model(self,*_,**__):
            return SimpleNamespace(content=json.dumps({'paragraphs':[{'text':'指导教师不超过','citations':['L1']}],'unknowns':[],
                'assessment':{'relevant':True,'evidence_sufficient':True,'supported':True,'essential_coverage':True,'issues':[],'scope':'complete'}}))
    state={'query':'还有其他活动值得报名吗？','evidence':[{'key':'L1','document_id':1,'title':'合成活动',
           'excerpt':'指导教师不超过2人。','parent_complete':True}],'format_calls':0}
    qa.generate(Flow(),state,'')
    assert not json.loads(state['answer'])['paragraphs']
