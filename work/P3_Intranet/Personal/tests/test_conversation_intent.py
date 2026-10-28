"""Cross-topic routing contracts, including deliberately wrong model decisions."""
from pathlib import Path
import sys
import pytest

HOME=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(HOME/'app'),str(HOME.parents[2]/'backend')]
import conversation_memory as memory
import conversation_intent as routing


def state(title):
    return {**memory.empty_state(),'topic_query':title+'相关信息',
            'items':[{'key':'d1','document_id':1,'title':title}], 'focus_keys':['d1']}


def wrong_clarify():
    return {'relation':'clarify','focus_keys':[],'query':'','clarification':'还有哪些事项？'}


@pytest.mark.parametrize('title,query,category',[
    ('青桐机器人竞赛报名通知','还有没有什么其他的竞赛值得报名？','竞赛'),
    ('晨曦奖学金申请通知','还有其他奖学金可以申请吗？','奖学金'),
    ('青禾图书馆开放安排','还有其他图书馆吗？','图书馆'),
    ('星河讲座通知','有没有其他讲座可以参加？','讲座'),
    ('大学物理课程选课通知','还有其他课程吗？','课程'),
])
def test_other_entities_override_wrong_clarification_without_a_business_topic_whitelist(title,query,category):
    result=memory.enforce(query,state(title),wrong_clarify())
    assert result['relation']=='followup' and result['intent']=='broaden'
    assert result['focus_keys']==[] and result['exclude_keys']==['d1']
    assert category in result['query'] and title not in result['query']
    assert query.strip('？?') in result['query']


@pytest.mark.parametrize('title,query',[
    ('青桐机器人竞赛报名通知','还有什么报名要求？'),
    ('晨曦奖学金申请通知','还有其他申请材料吗？'),
    ('青禾图书馆开放安排','还有其他开放时间要求吗？'),
    ('大学物理课程选课通知','需要哪些选课材料？'),
    ('星河讲座通知','还有哪些注意事项？'),
])
def test_properties_do_not_expand_or_switch_to_another_topic(title,query):
    value=memory.enforce(query,state(title),wrong_clarify())
    assert value['relation']=='followup' and value['focus_keys']==['d1']
    assert value.get('intent')!='broaden' and title in value['query']
    wrong={'relation':'followup','focus_keys':[],'query':'无关主题','clarification':'',
           'intent':'broaden','topic':'无关主题','missing':[]}
    value=memory.enforce(query,state(title),wrong)
    assert value['focus_keys']==['d1'] and value.get('intent')!='broaden'


@pytest.mark.parametrize('query',[
    '青禾图书馆几点开门？','晨曦奖学金如何申请？','大学物理课程如何选课？',
])
def test_new_subjects_do_not_inherit_a_competition(query):
    proposal={'relation':'new','focus_keys':[],'query':query,'clarification':''}
    result=memory.enforce(query,state('青桐机器人竞赛'),proposal)
    assert result['relation']=='new' and result['query']==query and result['focus_keys']==[]
    result=memory.enforce(query,state('青桐机器人竞赛'),wrong_clarify())
    assert result['relation']=='new' and result['query']==query


def test_explicit_new_alternative_category_does_not_get_pinned_to_previous_subject():
    result=memory.enforce('还有其他奖学金吗？',state('青桐机器人竞赛'),wrong_clarify())
    assert result['relation']=='new' and '竞赛' not in result['query']


@pytest.mark.parametrize('query',[
    '你在说什么，我问你还有没有其他的比赛？',
    '不是这个意思，我想问还有其他奖学金吗？',
])
def test_correction_leaves_bad_clarification_loop(query):
    title='工大杯物理实验竞赛' if '比赛' in query else '晨曦奖学金'
    previous=state(title); previous['pending_question']='还有其他的吗？';previous['pending_clarification']='还有其他的吗？'
    result=memory.enforce(query,previous,wrong_clarify())
    assert result['intent']=='broaden' and not result['clarification']
    assert '你在说什么' not in result['query']


def test_same_subject_notices_are_excluded_before_ranking_but_other_subjects_survive():
    docs={1:{'title':'青桐机器人竞赛报名通知','body':'甲'},
          2:{'title':'青桐机器人竞赛报名补充通知','body':'乙'},
          3:{'title':'青岚设计竞赛报名通知','body':'丙'},
          4:{'title':'晨曦奖学金申请通知','body':'丁'}}
    excluded=routing.excluded_document_ids(docs,state(docs[1]['title'])['items'],'竞赛')
    assert {1,2}<=excluded and 3 not in excluded and 4 not in excluded


def test_overview_replaces_conditions_without_excluding_the_previous_subject():
    before=state('青桐机器人竞赛'); before['constraints']=memory.constraints('2026年本科生竞赛')
    result=memory.enforce('那研究生有哪些竞赛？',before,wrong_clarify())
    assert result['intent']=='overview' and result['focus_keys']==[] and result['exclude_keys']==[]
    assert '研究生' in result['query'] and '本科生' not in result['query']


def test_generic_identical_titles_do_not_merge_different_subjects():
    docs={1:{'title':'图书馆开放安排','body':'甲馆安排'},2:{'title':'图书馆开放安排','body':'乙馆安排'}}
    assert routing.excluded_document_ids(docs,state(docs[1]['title'])['items'],'图书馆')=={1}


def test_quoted_identity_does_not_exclude_other_entities_sharing_category_words():
    docs={1:{'title':'“青桐杯”物理实验竞赛通知','body':'甲'},
          2:{'title':'“青岚杯”物理实验竞赛通知','body':'乙'}}
    assert routing.excluded_document_ids(docs,state(docs[1]['title'])['items'],'竞赛')=={1}


def test_exclusion_uses_current_full_titles_instead_of_prompt_truncation():
    prefix='共同前缀'*14
    docs={1:{'title':prefix+'“青桐课”课程通知','body':'甲'},
          2:{'title':prefix+'“星桥课”课程通知','body':'乙'}}
    item={'key':'d1','document_id':1,'title':docs[1]['title'][:48]}
    assert routing.excluded_document_ids(docs,[item],'课程')=={1}


def test_ambiguous_pronoun_still_clarifies():
    before=state('甲事项');before['items'].append({'key':'d2','document_id':2,'title':'乙事项'});before['focus_keys']=[]
    assert memory.enforce('它怎么申请？',before,wrong_clarify())['relation']=='clarify'


def test_a_truly_missing_comparison_target_is_not_forced_into_retrieval():
    proposal={**wrong_clarify(),'intent':'clarify','topic':'','missing':['comparison_target']}
    assert memory.enforce('它与另一个相比有什么区别？',state('甲事项'),proposal)['relation']=='clarify'
