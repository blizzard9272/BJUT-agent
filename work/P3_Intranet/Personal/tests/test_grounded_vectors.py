"""Hybrid recall must add semantic evidence without weakening source conditions."""
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[4]
sys.path[:0]=[str(ROOT/'backend'),str(Path(__file__).resolve().parents[1]/'app')]
import grounded_qa as qa
import pytest


def fixture():
    docs={1:{'id':1,'title':'合成机器人竞赛','body':'面向本科生开展工程创新。'},
          2:{'id':2,'title':'合成校友报道','body':'现阶段校友交流。'}}
    rows=[{'id':i,'document_id':i,'body':d['body']} for i,d in docs.items()]
    return docs,rows


def test_semantic_candidate_can_survive_zero_literal_topic_matches():
    docs,rows=fixture()
    assert not qa.rank_documents('科创比拼',docs,rows)[0]
    result,meta=qa.rank_documents('科创比拼',docs,rows,dense={1:{'score':.70,'base':rows[0]}})
    assert [r[3]['id'] for r in result]==[1]
    assert meta['mode']=='hybrid_document' and meta['candidates'][0]['coverage']==0
    assert meta['candidates'][0]['semantic_candidate']


def test_low_similarity_is_not_sufficient_for_unknown_specific_topic():
    docs,rows=fixture()
    result,_=qa.rank_documents('火星无人机竞赛',docs,rows,dense={1:{'score':.40,'base':rows[0]}})
    assert not result


def test_genre_guard_still_rejects_high_scoring_time_only_report():
    docs,rows=fixture()
    result,_=qa.rank_documents('本科生目前有哪些比赛',docs,rows,dense={2:{'score':.90,'base':rows[1]}})
    assert [r[3]['id'] for r in result]==[1]


def test_exact_title_and_past_date_conditions_still_bind_semantic_candidates():
    docs,rows=fixture()
    assert not qa.rank_documents('《不存在的合成通知》',docs,rows,dense={1:{'score':.90,'base':rows[0]}})[0]
    docs[1]['body']='本科生报名时间2020.1.1-2020.1.3。'
    rows[0]['body']=docs[1]['body']
    result,_=qa.rank_documents('本科生目前可以参加哪些竞赛',docs,rows,dense={1:{'score':.90,'base':rows[0]}})
    assert not result


def test_both_routes_contribute_to_fused_document_score():
    docs,rows=fixture()
    result,meta=qa.rank_documents('机器人竞赛',docs,rows,dense={1:{'score':.70,'base':rows[0]}})
    assert result[0][2]==2/61
    assert meta['candidates'][0]['dense_score']==.70


@pytest.mark.parametrize('mode,expected',[('hybrid_document','hybrid'),('bm25_document','bm25')])
def test_response_wrapper_and_completion_replay_preserve_actual_retrieval_route(monkeypatch,mode,expected):
    import personal_graph,rag_graph
    personal_graph.install()
    response={'agent':{'reading':{'documents':1},'reused_completed':True,'local_model_requests':3},
              'retrieval':{'pipeline':[{'mode':mode}],'hits':[]},'sources':[]}
    monkeypatch.setitem(personal_graph._originals,'ask',lambda *args,**kwargs:response)
    result=rag_graph.ask('synthetic',Path('synthetic-target.pg.json'))
    assert result['retrieval']['retrieval_mode']==expected
    assert result['retrieval']['embedding_status']==('ready' if expected=='hybrid' else 'not_used')
    assert result['agent']['local_model_requests']==0 and not result['model_called']
