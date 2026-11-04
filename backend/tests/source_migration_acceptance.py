"""Synthetic acceptance driver. Never uses an existing target or real model transport."""
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4


def mocks():
    from integrations import local_retrieval, local_model, collector_runtime
    from integrations.rag_langchain import ai_message
    local_retrieval.configuration=lambda: {'models':{local_retrieval.EMBED_MODEL:'a'*64,local_retrieval.RERANK_MODEL:'b'*64}}
    def request(target,path,payload):
        assert path=='/api/embed'
        vectors=[]
        for text in payload['input']:
            vector=[0.0]*1024
            # Stable synthetic vectors; these do not measure semantic quality.
            for char in text: vector[ord(char)%1024]+=1
            vectors.append(vector)
        return {'embeddings':vectors}
    local_retrieval.request=request
    def call(target,messages,choice,json_mode,schemas):
        if schemas:
            query=next(row['content'] for row in reversed(messages) if row['role']=='user')
            return {'content':'','tool_calls':[{'id':'synthetic-'+uuid4().hex,'type':'function',
                'function':{'name':'local_search','arguments':json.dumps({'query':query})}}]},'stop',{}
        payload=json.loads(messages[-1]['content'])
        evidence=payload.get('evidence',[])
        keys=[row['key'] for row in evidence]
        answer={'paragraphs':[{'text':'合成迁移活动的材料费为42元。','citations':keys[:1]}] if keys else [],'unknowns':[]}
        if 'draft' in payload:
            answer['assessment']={'relevant':True,'evidence_sufficient':True,'supported':True,
                'essential_coverage':True,'scope':'complete','issues':[]}
        return {'content':json.dumps(answer,ensure_ascii=False)},'stop',{}
    local_model.call=call
    def no_collector(self): raise RuntimeError('collector_dependency_missing')
    collector_runtime.CollectorRuntime.start=no_collector
    # Fail rather than accidentally using the shared collector on shutdown.
    collector_runtime.CollectorRuntime.stop=lambda self: False


def prepare(root,project):
    os.environ['BJUT_RUNTIME_ROOT']=str(root)
    import psycopg
    from psycopg import sql
    from alembic.config import Config
    from alembic import command
    from persistence.postgres_store import engine_for
    from persistence.rag_budget import POLICY
    from persistence import portal_store, conversation_store, processing_store, asset_store
    from agent.rag_state import setup
    root.mkdir(parents=True,exist_ok=True)
    name='bjut_p1_conv_migration_'+uuid4().hex[:10]
    with psycopg.connect(host='127.0.0.1',port=int(os.environ.get('BJUT_TEST_PG_PORT','55543')),user='migration_test',dbname='postgres',autocommit=True) as c:
        c.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    credentials=root/'credentials.url'
    credentials.write_text(f"postgresql+psycopg://migration_test@127.0.0.1:{os.environ.get('BJUT_TEST_PG_PORT','55543')}/{name}",encoding='utf-8')
    with psycopg.connect(host='127.0.0.1',port=int(os.environ.get('BJUT_TEST_PG_PORT','55543')),user='migration_test',dbname=name,autocommit=True) as c:
        c.execute('CREATE EXTENSION vector')
    target=root/'data/bjut.pg.json';target.parent.mkdir()
    ident=uuid4().hex
    target.write_text(json.dumps({'backend':'postgresql','database':name,'credentials_file':str(credentials),
        'data_domain':'internal_personal','space_id':ident,'local_model_only':True}),encoding='utf-8')
    config=Config();config.set_main_option('script_location',str(project/'backend/migrations'))
    config.attributes['database_url']=credentials.read_text('utf-8');command.upgrade(config,'p3_0004')
    run='P33-SYNTHETIC-'+uuid4().hex
    with engine_for(str(target)).begin() as c:
        c.exec_driver_sql('ALTER TABLE p3_space DROP CONSTRAINT p3_space_data_domain_check')
        c.exec_driver_sql("ALTER TABLE p3_space ADD CONSTRAINT p3_space_data_domain_check CHECK(data_domain IN ('public','internal_simulated','internal_personal'))")
        c.exec_driver_sql("INSERT INTO p3_space(singleton,space_id,data_domain,external_allowed) VALUES(1,%s,'internal_personal',false)",(ident,))
        c.exec_driver_sql("INSERT INTO p32_model_route(singleton,endpoint,model,digest,context_tokens,max_output_tokens,verified_tools) VALUES(1,'http://127.0.0.1:11435','qwen3:4b-instruct-2507-q4_K_M',%s,8192,900,true)",('a'*64,))
        c.exec_driver_sql('INSERT INTO rag_run VALUES(1,%s,%s,%s)',(run,json.dumps(POLICY,sort_keys=True,separators=(',',':')),datetime.now(timezone.utc).isoformat()))
    portal_store.init_schema(target);setup(target);conversation_store.upgrade(target)
    processing_store.upgrade(target);asset_store.upgrade(target)
    (root/'runtime').mkdir();(root/'private').mkdir()
    # Synthetic exact-origin fixture, no request is made to it.
    (root/'private/approved-origins.json').write_text(json.dumps({'version':2,'destinations':[
        {'host':'my.bjut.edu.cn','protocol':'https','port':443,'addresses':['192.0.2.1'],'destination_id':'synthetic-only'}]}),encoding='utf-8')
    notice={'title':'【合成验收】源码迁移活动通知','body':'此通知仅用于隔离技术验收，不是学校真实通知。合成迁移活动的材料费为42元，办理地点为合成楼208室。申请者应提交签字申请表。本通知的各份附件独立保留，不能将未读取原件当作已解析事实。',
        'url':'https://my.bjut.edu.cn/synthetic-source-migration','category':'校发通知','department':'合成部门'}
    portal_store.upsert_notice(target,notice,'synthetic-source-migration')
    if os.environ.get('BJUT_STAGE3')=='1':
        portal_store.upsert_notice(target,dict(notice,title='【合成哨兵】历史不可用资料',body=notice['body']+'禁止召回哨兵词CLOSED3199。',url='https://my.bjut.edu.cn/synthetic-disabled'),'synthetic-disabled')
        with engine_for(str(target)).begin() as c:
            c.exec_driver_sql('UPDATE documents SET enabled=0 WHERE id=2')
            c.exec_driver_sql("INSERT INTO document_status_state(document_id,changed_at,revision) VALUES(2,'2026-01-01',7)")
            c.exec_driver_sql("INSERT INTO faqs(id,question,answer,review_status,reviewed_at) VALUES(9001,'合成历史固定问题','历史固定答案不应被读取','reviewed','2026-01-01')")
    from retrieval.search import build_index
    from retrieval.hybrid_search import prepare_index
    mocks();build_index(target);prepare_index(target)
    runtime={'home':str(root),'target':str(target),'frontend_dist':str(project/'frontend/dist'),
        'port':int(os.environ.get('BJUT_TEST_API_PORT','55544')),'data_domain':'internal_personal','external_allowed':False,'rag_budget_run_id':run}
    (root/'runtime/personal.json').write_text(json.dumps(runtime),encoding='utf-8')
    (root/'prepared.json').write_text(json.dumps({'target':str(target),'database':name,'run':run}),encoding='utf-8')
    print(json.dumps({'prepared':True,'synthetic_only':True,'revision':'p3_0004'}))


def serve():
    mocks()
    import main
    import uvicorn
    application=main.create_app()
    # This is test-only provenance, not a product switch.
    application.state.source_migration_simulation=True
    uvicorn.run(application,host='127.0.0.1',port=int(__import__('core.paths',fromlist=['Paths']).Paths.load().runtime['port']),log_level='warning',access_log=False)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['prepare','serve'])
    p.add_argument('--root',type=Path);p.add_argument('--project',type=Path);a=p.parse_args()
    if a.action=='prepare':prepare(a.root.resolve(),a.project.resolve())
    else:serve()
