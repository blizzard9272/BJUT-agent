"""Behavioral contracts using synthetic sources, without model/network calls."""
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[3]
from agent import grounded_qa as qa
from agent import section_read
import pytest


def sources():
    docs={1:{'id':1,'title':'本科生机器人竞赛报名通知','body':'机器人竞赛。仅限一年级；先加入课堂，再通过小程序报名。'},
          2:{'id':2,'title':'本科生机器人竞赛报名通知','body':'机器人竞赛补充安排；报名结束后提交作品。'},
          3:{'id':3,'title':'机器人竞赛设计赛道','body':'机器人竞赛设计赛道，2人组队。'},
          4:{'id':4,'title':'校园工作简报','body':'机器人竞赛报名通知。简报仅提及名称。'}}
    rows=[{'id':i,'document_id':i,'body':d['body']} for i,d in docs.items()]
    return docs,rows


def test_multiple_primary_sources_and_duplicate_titles_keep_distinct_bodies():
    docs,rows=sources()
    ranked,meta=qa.rank_documents('介绍一下本科生机器人竞赛的相关信息',docs,rows)
    assert {r[3]['id'] for r in ranked}=={1,2,3}
    assert 4 not in meta['selected']
    assert meta['collection_complete'] is False


def test_same_title_and_body_is_deduplicated_but_not_similar_titles():
    docs,rows=sources(); docs[5]=dict(docs[1],id=5)
    rows.append({'id':5,'document_id':5,'body':docs[5]['body']})
    ranked,_=qa.rank_documents('机器人竞赛介绍',docs,rows)
    ids={r[3]['id'] for r in ranked}
    assert len(ids & {1,5})==1 and {2,3} <= ids


def test_named_multi_document_question_does_not_lose_a_different_topic_or_missing_title():
    docs,rows=sources()
    docs[6]={'id':6,'title':'合成图书馆开放安排','body':'周一至周五开放。'}
    rows.append({'id':6,'document_id':6,'body':docs[6]['body']})
    ranked,meta=qa.rank_documents('分别总结《本科生机器人竞赛报名通知》和《合成图书馆开放安排》以及《不存在的材料》',docs,rows)
    assert {r[3]['id'] for r in ranked}=={1,2,6}
    assert meta['unmatched_subjects']==['不存在的材料']


def test_unknown_topic_is_not_replaced_by_generic_student_matches():
    docs,rows=sources()
    ranked,_=qa.rank_documents('火星无人机基地的本科生竞赛怎么报名',docs,rows)
    assert ranked==[]


def test_short_source_loads_all_even_when_the_question_is_precise():
    body='合成通知\n\n一、作品\n准备实验操作视频与PPT。\n\n二、报名\n仅限一年级；先加课堂，再通过小程序报名。\n\n三、奖项\n一等奖15%、二等奖20%。'
    assert qa.select_sections(body,'介绍合成通知的相关信息')==[(body,'whole_document',True)]
    detail=qa.select_sections(body,'合成通知怎么报名')
    assert detail==[(body,'whole_document',True)]


def test_precise_registration_window_is_not_replaced_by_title_or_publication_date():
    body=('【本科生机器人竞赛】报名通知\n\n首次发布时间2026年10月1日。\n\n'
          '一、竞赛形式\n2人组队。\n\n二、竞赛日程\n1.报名。时间：2026.11.2-2026.11.13\n\n'
          '三、报名\n先加入课堂，再通过小程序登记。\n\n四、奖项\n设成功参赛奖。')
    selected=qa.select_sections(body,'机器人竞赛什么时候报名？')
    text='\n'.join(s[0] for s in selected)
    assert '2026.11.2-2026.11.13' in text and '先加入课堂' in text
    assert selected==[(body,'whole_document',True)]


def test_long_read_preserves_whole_section_and_does_not_claim_parent_complete():
    prefix='一、历史背景\n'+('历史介绍。'*800)+'\n'
    selected='二、机器人竞赛报名\n报名11月1日至9日。\n须先登记再交作品。\n'
    suffix='三、其他事项\n'+('无关内容。'*800)
    reads=qa.select_sections(prefix+selected+suffix,'介绍机器人竞赛报名相关信息')
    assert reads==[(selected,'complete_related_sections',False)]
    assert reads[0][0] in prefix+selected+suffix


def test_oversized_single_section_is_not_silently_truncated():
    body='一、机器人竞赛\n'+'机器人竞赛要求。'*1000
    assert qa.select_sections(body,'介绍机器人竞赛相关信息')==[]


def test_date_facts_accept_paraphrase_but_not_start_only_or_separate_stages():
    raw=[{'excerpt':'作品提交。时间2026.11.30-2026.12.4。分组时间2026.12.4-2026.12.7。'}]
    good={'paragraphs':[{'text':'11月30日至12月4日交作品；12月4日至7日分组，12月7日评审。'}]}
    bad={'paragraphs':[{'text':'11月30日至12月4日交作品，12月4日分组，12月7日评审。'}]}
    assert qa.missing_intervals(raw,good)==[]
    assert len(qa.missing_intervals(raw,bad))==1


def test_fact_guard_checks_action_artifact_and_unsupported_absence_without_verbatim_rule():
    evidence=[{'excerpt':'准备PPT和讲课视频。\n发布单位：合成学院、教务处。'}]
    good={'paragraphs':[{'text':'提交演示文稿及讲课录像。发布单位为合成学院、教务处。'}]}
    bad={'paragraphs':[{'text':'录制视频，由合成学院主办，教务处协办。未提及其他竞赛。'}]}
    assert qa.fact_warnings(evidence,good,True)==[]
    warnings=qa.fact_warnings(evidence,bad,True)
    assert all(any(marker in warning for warning in warnings) for marker in ('PPT','主办','协办','未提及'))


def test_optional_publisher_role_can_be_removed_without_dropping_action_facts():
    evidence=[{'excerpt':'合成竞赛，发布单位合成学院。仅限一年级，2人组队。'}]
    answer={'paragraphs':[{'text':'合成竞赛，由合成学院主办。\n仅限一年级，2人组队。','citations':['L1']}],'unknowns':[]}
    cleaned,count=qa.prune_invented_roles(evidence,answer)
    assert count==1 and '主办' not in cleaned['paragraphs'][0]['text']
    assert '仅限一年级，2人组队' in cleaned['paragraphs'][0]['text']
    assert '主办' in answer['paragraphs'][0]['text']


def test_bounded_fact_completion_uses_existing_source_only_and_accepts_paraphrase():
    evidence=[{'key':'L1','excerpt':'合成活动拟定于12月4日举行。\n\n分组时间2026.12.4-2026.12.7。\n\n准备PPT和讲课视频。'}]
    incomplete={'paragraphs':[{'text':'分组于12月4日开始。','citations':['L1']}],'unknowns':[]}
    repaired,count=qa.restore_critical_source_facts(evidence,incomplete)
    assert count==3 and qa.fact_warnings(evidence,repaired,True)==[]
    good={'paragraphs':[{'text':'活动计划12月4日举行，12月4日至7日分组，准备演示文稿和授课录像。','citations':['L1']}],'unknowns':[]}
    unchanged,count=qa.restore_critical_source_facts(evidence,good)
    assert count==0 and unchanged==good


def test_unasked_gap_does_not_override_explicit_cohort_restriction():
    evidence=[{'excerpt':'本活动仅限2025级本科生。'}]
    answer={'paragraphs':[{'text':'仅限2025级本科生，未提及其他年级能否参与，也未说明其他活动。','citations':['L1']}],'unknowns':[]}
    cleaned,count=qa.prune_invented_roles(evidence,answer)
    assert count==2 and '仅限2025级本科生' in cleaned['paragraphs'][0]['text']
    assert '未提及' not in cleaned['paragraphs'][0]['text']
    variant={'paragraphs':[{'text':'仅限2025级本科生，其他年级本科生暂无相关信息。','citations':['L1']}],'unknowns':[]}
    cleaned,count=qa.prune_invented_roles(evidence,variant)
    assert count==1 and '暂无相关信息' not in cleaned['paragraphs'][0]['text']


def test_legacy_completed_portal_summary_still_checks_version_and_space(monkeypatch):
    from agent import personal_graph; from agent import rag_graph; from persistence import storage; from persistence import portal_store; from integrations import local_model
    from integrations.llm_client import ModelError
    personal_graph.install()
    doc={'id':1,'title':'合成通知','body':'合成正文。','enabled':True,'space_id':'personal','content_fingerprint':'v1'}
    notice={'normalized_url':'https://my.bjut.edu.cn/synthetic','revision':1,'content_fingerprint':'pf','body':doc['body']}
    source={'origin':'portal','document_id':1,'space_id':'personal','content_fingerprint':'v1',
            'portal_revision':1,'portal_fingerprint':'pf','url':notice['normalized_url']}
    monkeypatch.setattr(storage,'get_document',lambda *_:dict(doc))
    monkeypatch.setattr(portal_store,'get_notice',lambda *_:dict(notice))
    monkeypatch.setattr(local_model,'evidence_allowed',lambda *_:True)
    monkeypatch.setattr(section_read,'_portal_fingerprint',lambda *_:'pf')
    monkeypatch.setattr(section_read,'portal_fingerprints',lambda *_:{'pf'})
    rag_graph.validate_sources([source],None)
    for key,value in [('portal_revision',2),('space_id','other'),('content_fingerprint','old')]:
        with pytest.raises(ModelError) as error:
            rag_graph.validate_sources([dict(source,**{key:value})],None)
        assert error.value.code=='sources_changed'


def test_paraphrased_summary_is_not_validated_by_literal_list_matching(monkeypatch):
    # The active pipeline must accept natural paraphrase and review against raw
    # source, rather than enforcing the old substring list checker.
    import json
    from types import SimpleNamespace
    def obsolete(*_): raise AssertionError('literal matching must not be used')
    monkeypatch.setattr(section_read,'missing_list_items',obsolete)
    seen=[]
    class Flow:
        def model(self,state,key,messages,*args,**kw):
            payload=json.loads(messages[-1]['content']);seen.append(payload)
            answer={'paragraphs':[{'text':'先进入课堂，随后在小程序完成登记。','citations':['L1']}],'unknowns':[]}
            if ':review:' in key:
                answer['assessment']={'relevant':True,'evidence_sufficient':True,'supported':True,'essential_coverage':True,'issues':[]}
            return SimpleNamespace(content=json.dumps(answer,ensure_ascii=False))
    state={'query':'介绍活动相关信息','evidence':[{'key':'L1','document_id':1,'title':'活动',
            'excerpt':'先加入课堂，再通过小程序报名。','parent_complete':True}],'format_calls':0}
    qa.generate(Flow(),state,'仅依据原文回答。')
    assert len(seen)==2 and seen[1]['evidence']==seen[0]['evidence']
    assert '随后在小程序' in state['answer']


def test_review_blocks_incomplete_answer_instead_of_presenting_partial_as_complete():
    import json
    from types import SimpleNamespace
    class Flow:
        def model(self,state,key,*args,**kw):
            value={'paragraphs':[{'text':'只写报名时间。','citations':['L1']}],'unknowns':[]}
            if ':review:' in key:
                value['assessment']={'relevant':True,'evidence_sufficient':True,'supported':True,'essential_coverage':False,'issues':['遗漏操作顺序']}
            return SimpleNamespace(content=json.dumps(value,ensure_ascii=False))
    state={'query':'介绍活动相关信息','evidence':[{'key':'L1','document_id':1,'title':'合成活动',
           'excerpt':'报名时先登记后提交作品。','parent_complete':True}],'format_calls':0}
    qa.generate(Flow(),state,'')
    value=json.loads(state['answer'])
    assert value['paragraphs']==[] and value['unknowns']


@pytest.mark.parametrize('change',['disabled','body','version','permission'])
def test_expanded_body_still_rejects_changed_or_unpermitted_source(monkeypatch,change):
    from persistence import storage; from retrieval import search as retrieval; from integrations import local_model; from persistence import portal_store
    from integrations.llm_client import ModelError
    doc={'id':1,'enabled':True,'body':'合成活动正文。','content_fingerprint':'v1','status_revision':0}
    read={'document_id':1,'content_fingerprint':'v1','status_revision':0,'excerpt':doc['body'],
          'body_sha256':section_read.body_sha256(doc['body']),
          'excerpt_sha256':section_read.body_sha256(doc['body']),'_base_hit':{'document_id':1,'status_revision':0}}
    monkeypatch.setattr(retrieval,'validate_evidence',lambda *_:None)
    monkeypatch.setattr(storage,'get_document',lambda *_:dict(doc))
    monkeypatch.setattr(local_model,'evidence_allowed',lambda *_:True)
    monkeypatch.setattr(portal_store,'get_notice',lambda *_:None)
    section_read.validate_read(read,None)
    if change=='disabled': doc['enabled']=False
    if change=='body': doc['body']+='迟到修改。'
    if change=='version': doc['content_fingerprint']='v2'
    if change=='permission': monkeypatch.setattr(local_model,'evidence_allowed',lambda *_:False)
    with pytest.raises(ModelError) as error:
        section_read.validate_read(read,None)
    assert error.value.code=='sources_changed'


def test_basic_topic_without_overview_magic_words_is_still_an_overview():
    assert qa.intent('本科生科技竞赛有什么安排？')=='overview'
    assert qa.intent('工大杯物理实验竞赛什么时候报名？')=='detail'


def test_each_named_document_is_reviewed_against_its_own_shared_question():
    query = '请分别介绍《合成机器人竞赛》和《合成设计竞赛》的研究生报名条件和2027年截止时间'
    for title, other in [('合成机器人竞赛','合成设计竞赛'), ('合成设计竞赛','合成机器人竞赛')]:
        question = qa.question_for_document(query, title)
        assert title in question and other not in question
        assert all(word in question for word in ('研究生','报名条件','2027年','截止时间'))
    query = '《合成竞赛》的报名条件是什么？'
    assert qa.question_for_document(query, '合成竞赛') == query


def test_focused_old_dates_cannot_answer_a_new_year_or_fall_back_to_other_documents(monkeypatch):
    from retrieval import search as retrieval; from integrations import local_model
    doc = {'id':1,'title':'合成竞赛','body':'报名时间为2026年10月28日至2026年11月8日。'}
    monkeypatch.setattr(retrieval, 'load_snapshot', lambda _:({}, {1:doc}, [{'id':1,'document_id':1}], {}))
    monkeypatch.setattr(local_model, 'evidence_allowed', lambda *args:True)
    monkeypatch.setattr(qa, 'rank_documents', lambda *args,**kwargs:pytest.fail('A focused question must not fall back to another subject'))
    result = qa.search_and_read('2027年《合成竞赛》怎么报名？', None,
                                rewritten_query='2026年合成竞赛',use_vectors=True,document_ids=[1])
    assert result['local'] == {} and result['expanded_reads'] == {}
    assert result['retrieval_pipeline'][0]['outside_year_scope'] == [1]


def test_focused_unpermitted_document_is_rejected_before_reading(monkeypatch):
    from retrieval import search as retrieval; from integrations import local_model
    from integrations.llm_client import ModelError
    monkeypatch.setattr(retrieval,'load_snapshot',lambda _:({}, {1:{'id':1}}, [], {}))
    monkeypatch.setattr(local_model,'evidence_allowed',lambda *args:False)
    with pytest.raises(ModelError) as error:
        qa.search_and_read('怎么报名？',None,use_vectors=True,document_ids=[1])
    assert error.value.code == 'sources_changed'
