"""Hybrid recall must add semantic evidence without weakening source conditions."""
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[3]
from agent import grounded_qa as qa
import pytest


@pytest.mark.parametrize('still_permitted',[True,False])
def test_cloud_prefilter_keeps_live_permission_validation(monkeypatch,still_permitted):
    from retrieval import search
    from security import cloud_scope
    from persistence import asset_store
    docs={1:{'id':1,'title':'合成资料甲','body':'合成正文'},
          2:{'id':2,'title':'已停用资料乙','body':'不可使用的正文'}}
    checked=[];ranked=[]
    monkeypatch.setattr(search,'load_snapshot',lambda _:({},docs,[],[]))
    monkeypatch.setattr(cloud_scope,'configuration',
                        lambda _:{'version':3,'documents':{},'material_scope':'library'})
    def allowed(target,documents=None,**kwargs):
        # One live scope resolution per search replaces the per-document loop.
        checked.append(sorted(documents))
        return {1,2} if still_permitted else set()
    monkeypatch.setattr(cloud_scope,'allowed_document_ids',allowed)
    monkeypatch.setattr(asset_store,'filter_documents',lambda _,items:items)
    monkeypatch.setattr(asset_store,'requested_ids',lambda *_:[])
    def rank(query,documents,rows,**kwargs):
        ranked.extend(documents)
        return [],{'selected':[]}
    monkeypatch.setattr(qa,'rank_documents',rank)
    result=qa.search_and_read('不存在的合成主题',Path('synthetic.pg.json'))
    assert checked==[[1,2]]
    assert ranked==([1,2] if still_permitted else [])
    assert not result['expanded_reads']


def test_cloud_tool_accepts_real_tuple_evidence_and_removes_denied_sources(monkeypatch):
    from agent import personal_graph,rag_agent
    from security import cloud_scope
    from retrieval import cloud_retrieval
    from integrations import local_model
    from persistence import storage
    personal_graph.install()
    hit={'document_id':1,'chunk_id':11};denied={'document_id':2,'chunk_id':22}
    monkeypatch.setattr(cloud_scope,'configuration',lambda _:{'documents':{'1':'v'}})
    monkeypatch.setattr(cloud_retrieval,'enabled',lambda _:False)
    monkeypatch.setattr(qa,'search_and_read',lambda *args,**kwargs:{
        'local':{'a':('L1',hit),'b':('L2',denied)},'hits':[hit,denied],
        'expanded_reads':{'L1':{'_base_hit':hit},'L2':{'_base_hit':denied}}})
    monkeypatch.setattr(storage,'get_document',lambda _,did:{'id':did})
    monkeypatch.setattr(local_model,'evidence_allowed',lambda _,doc:doc['id']==1)
    result=rag_agent.execute_tool({'query':'合成主题'},Path('synthetic.pg.json'),None,'local_search',{})
    assert result['local']=={'a':('L1',hit)}
    assert result['hits']==[hit]
    assert list(result['expanded_reads'])==['L1']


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
    from agent import personal_graph; from agent import rag_graph
    personal_graph.install()
    response={'agent':{'reading':{'documents':1},'reused_completed':True,'local_model_requests':3},
              'retrieval':{'pipeline':[{'mode':mode}],'hits':[]},'sources':[]}
    monkeypatch.setitem(personal_graph._originals,'ask',lambda *args,**kwargs:response)
    result=rag_graph.ask('synthetic',Path('synthetic-target.pg.json'))
    assert result['retrieval']['retrieval_mode']==expected
    assert result['retrieval']['embedding_status']==('ready' if expected=='hybrid' else 'not_used')
    assert result['agent']['local_model_requests']==0 and not result['model_called']
