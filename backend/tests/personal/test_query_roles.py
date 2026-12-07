"""Synthetic regressions for query roles, equivalents and date-stage limits."""
from pathlib import Path
import sys
from datetime import date
ROOT=Path(__file__).resolve().parents[3]
import pytest
from agent import grounded_qa as qa
from agent import query_analysis as query


@pytest.mark.parametrize('word',['现阶段','目前','当前','现在','近期','最近','这段时间','眼下'])
def test_relative_time_cannot_outweigh_actual_subject(word, monkeypatch):
    monkeypatch.setattr(query, 'today', lambda: date(2026, 10, 25))
    docs={1:{'id':1,'title':'合成机器人竞赛报名通知','body':'本科生2人组队报名。2026.11.2-2026.11.13。'},
          2:{'id':2,'title':'合成工程大赛通知','body':'全日制本科生报名。'},
          3:{'id':3,'title':'校友活动报道','body':word+'校友重聚分享学习经验。'}}
    rows=[{'id':i,'document_id':i,'body':d['body']} for i,d in docs.items()]
    selected,meta=qa.rank_documents('本科生可以参加'+word+'哪些比赛？',docs,rows)
    assert {r[3]['id'] for r in selected}=={1,2}
    assert meta['query_conditions']['audiences']==['本科生']
    assert meta['query_conditions']['relative_time']==[word]
    assert meta['query_conditions']['topic_terms']==['竞赛']


@pytest.mark.parametrize('noun',['比赛','竞赛','赛事','大赛'])
def test_equivalent_subject_terms_apply_to_source_titles_and_bodies(noun):
    docs={1:{'id':1,'title':'合成机器人竞赛','body':'面向本科生。'},2:{'id':2,'title':'合成数学比赛','body':'面向本科生。'}}
    rows=[{'id':i,'document_id':i,'body':d['body']} for i,d in docs.items()]
    result,_=qa.rank_documents('本科生有哪些'+noun,docs,rows)
    assert {r[3]['id'] for r in result}=={1,2}


@pytest.mark.parametrize('noun',['会议','讲座','活动'])
def test_role_separation_also_works_outside_competitions(noun):
    docs={1:{'id':1,'title':'合成校园'+noun,'body':'欢迎学生参加。'},2:{'id':2,'title':'新闻报道','body':'现阶段校园工作持续开展。'}}
    rows=[{'id':i,'document_id':i,'body':d['body']} for i,d in docs.items()]
    result,_=qa.rank_documents('现阶段有哪些'+noun,docs,rows)
    assert [r[3]['id'] for r in result]==[1]


def test_unknown_specific_topic_is_not_dropped_by_rewrite_or_normalization():
    assert not query.safe_rewrite('火星无人机有哪些比赛','本科生竞赛')
    assert '火星' in query.analyze_query('现阶段火星无人机有哪些比赛')['topic_terms']
    assert not query.safe_rewrite('2027年本科生竞赛','本科生竞赛')
    assert not query.safe_rewrite('不是本科生能参加吗','本科生竞赛')


def test_literal_title_and_relative_time_outside_title_remain_distinct():
    frame=query.analyze_query('总结《现阶段本科生竞赛安排》',as_of=date(2026,10,25))
    assert frame['relative_time']==[] and frame['audiences']==[]
    assert '现阶段' in frame['topic_terms']


def test_registration_windows_preserve_stage_and_current_date():
    raw=('发布时间：2026-10-21\n\n报名。时间：2026.11.2-2026.11.13\n\n'
         '作品提交。时间：2026.11.30-2026.12.4\n\n答辩分组。时间：2026.12.4-2026.12.7')
    facts=query.date_evidence(raw,'2026年合成竞赛',as_of=date(2026,10,25))
    assert facts['availability']=='registration_upcoming'
    registration=[f for f in facts['facts'] if f['phase']=='registration']
    assert len(registration)==1 and registration[0]['start']=='2026-11-02'
    assert registration[0]['end']=='2026-11-13'
    assert query.date_evidence(raw,'2026年合成竞赛',as_of=date(2026,11,4))['availability']=='registration_open'
    assert query.date_evidence(raw,'2026年合成竞赛',as_of=date(2026,11,15))['availability']=='registration_ended'


def test_future_deadline_does_not_establish_registration_open():
    result=query.date_evidence('报名截至2026年12月31日。','2027年合成竞赛',as_of=date(2026,10,25))
    assert result['availability']=='deadline_not_passed_start_unconfirmed'
    warning=qa.temporal_warnings({'relative_time':['目前']},result,{'paragraphs':[{'text':'目前可报名。'}]})
    assert warning


def test_immediate_start_only_uses_publication_date_when_source_explicitly_binds_it():
    result=query.date_evidence('报名自即日起至2026年12月31日。','2027年合成竞赛',as_of=date(2026,10,25),published_at='2026-10-21')
    assert result['availability']=='registration_open'
    plain=query.date_evidence('报名截至2026年12月31日。','2027年合成竞赛',as_of=date(2026,10,25),published_at='2026-10-21')
    assert plain['availability']=='deadline_not_passed_start_unconfirmed'


@pytest.mark.parametrize('question',['本科生目前能参加什么赛事？','本科生能报哪几项比赛？','现在有啥竞赛可以参加？'])
def test_natural_list_paraphrase_stays_overview_and_keeps_topic(question):
    assert qa.intent(question)=='overview'
    assert query.analyze_query(question)['topic_terms']==['竞赛']


def test_explicitly_open_query_is_not_confused_with_upcoming():
    frame=query.analyze_query('目前有哪些正在报名的比赛？')
    assert frame['registration_phase']=='open_only' and frame['topic_terms']==['竞赛']


def test_team_sizes_are_not_misread_as_past_registration_dates():
    result=query.date_evidence('报名截止以另行通知为准，2-3人组队。','2026年合成竞赛',as_of=date(2026,10,25))
    assert result['facts']==[] and result['availability']=='unknown'


def test_date_intervals_remain_bound_to_their_action_not_just_digits():
    context=query.date_evidence('提交作品。时间2026.11.30-2026.12.4\n\n答辩分组。时间2026.12.4-2026.12.7\n\n答辩评审。时间2026.12.7','2026年合成通知',as_of=date(2026,10,25))
    assert [f['phase'] for f in context['facts']]==['submission','grouping','review']
    assert query.phase_range_warnings(context,[{'text':'答辩将于2026年12月4日至7日举行。'}])
    assert not query.phase_range_warnings(context,[{'text':'12月4日至7日进行答辩小组分配，12月7日评审。'}])


def test_event_title_year_does_not_silently_change_registration_year():
    result=query.date_evidence('报名截至2026 年 12 月 31 日。','2027年合成竞赛',as_of=date(2026,10,25))
    assert result['facts'][0]['end']=='2026-12-31'
    ambiguous=query.date_evidence('报名截至12月31日。','2027年合成竞赛',as_of=date(2026,10,25))
    assert ambiguous['facts'][0]['end'] is None and ambiguous['availability']=='unknown'


def test_participation_count_accepts_natural_paraphrase_and_detects_omission():
    evidence=[{'excerpt':'竞赛以2-3人组队完成题目。'}]
    assert not query.missing_participant_ranges(evidence,{'paragraphs':[{'text':'参赛队伍为两至三名同学。'}]})
    assert not query.missing_participant_ranges(evidence,{'paragraphs':[{'text':'两三人组队即可。'}]})
    assert query.missing_participant_ranges(evidence,{'paragraphs':[{'text':'需组队准备PPT。'}]})


def test_upcoming_can_be_described_as_preparation_but_not_currently_eligible():
    frame={'relative_time':['现阶段']};dates={'availability':'registration_upcoming'}
    assert qa.temporal_warnings(frame,dates,{'paragraphs':[{'text':'现阶段本科生可参与此赛，但报名尚未开始。'}]})
    assert not qa.temporal_warnings(frame,dates,{'paragraphs':[{'text':'目前可关注此赛并提前准备，11月2日开始报名。'}]})


@pytest.mark.parametrize('opening',['本科生目前可参加的赛事为合成赛事。','本科生可以参加的现阶段比赛是合成赛事。'])
def test_optional_current_headline_can_be_clarified_without_losing_facts(opening):
    frame={'relative_time':['目前']};dates={'availability':'registration_upcoming'}
    original={'paragraphs':[{'text':opening+'\n仅限2025级本科生，11月2日至13日报名。','citations':['L1']}]}
    clarified,count=qa.clarify_temporal_framing(frame,dates,original)
    assert count==1 and '可提前关注' in clarified['paragraphs'][0]['text']
    assert clarified['paragraphs'][0]['text'].endswith('仅限2025级本科生，11月2日至13日报名。')
    assert clarified['paragraphs'][0]['citations']==['L1']
    assert original['paragraphs'][0]['text'].startswith(opening)
    assert not qa.temporal_warnings(frame,dates,clarified)
    unchanged,count=qa.clarify_temporal_framing(frame,{'availability':'unknown'},original)
    assert unchanged==original and count==0


@pytest.mark.parametrize('text',['目前仅限本科生可以参加，报名须核对日期。','目前可以参加的并不是所有人。'])
def test_concrete_current_conditions_are_not_rewritten_as_optional_headlines(text):
    original={'paragraphs':[{'text':text}]}
    assert qa.clarify_temporal_framing({'relative_time':['目前']},{'availability':'registration_upcoming'},original)==(original,0)


def test_past_registration_not_in_current_participation_list_but_detail_still_available():
    docs={1:{'id':1,'title':'2020年合成竞赛','body':'本科生报名时间2020.1.1-2020.1.3。'}}
    rows=[{'id':1,'document_id':1,'body':docs[1]['body']}]
    selected,_=qa.rank_documents('本科生目前可以参加哪些比赛',docs,rows)
    assert selected==[]
    selected,_=qa.rank_documents('《2020年合成竞赛》报名时间是什么',docs,rows)
    assert selected
