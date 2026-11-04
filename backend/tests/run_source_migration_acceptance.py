"""Real TCP lifecycle check using synthetic files and explicitly mocked model transports."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4
import httpx


def run(python,project,state,output,source,port=55544,pg_port=55543):
    selected=json.loads((state/'prepared.json').read_text('utf-8'))
    assert selected['database'].startswith('bjut_p1_conv_migration_'), 'synthetic_target_required'
    token='synthetic-source-migration-control'
    (state/'private/collector.token').write_text(token,encoding='ascii')
    output.mkdir(parents=True,exist_ok=True)
    env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8',BJUT_SOURCE_ROOT=str(source),
        BJUT_RUNTIME_ROOT=str(state),BJUT_RUNTIME_FILE=str(state/'runtime/personal.json'),
        BJUT_FRONTEND_DIST=str(project/'frontend/dist'),
        BJUT_COLLECTOR_ROOT=str(project/'services/portal-collector'),
        BJUT_PARSER_ROOT=os.environ.get('BJUT_PARSER_ROOT',str(project/'work/P3_Intranet/Personal/AssetRuntime')),
        BJUT_PARSER_SOURCE_ROOT=str(project/'services/document-parser'),BJUT_VERSION_FILE=str(project/'VERSION'),
        BJUT_PROVIDER_CALLS_ALLOWED='false',BJUT_EMBEDDING_ENABLED='false')
    env.pop('PYTHONPATH',None);env.pop('BJUT_ENV_FILE',None)
    harness=output/'serve_synthetic.py'
    shutil.copyfile(project/'backend/tests/source_migration_acceptance.py',harness)
    records=[]
    imported=subprocess.run([str(python),'-c',
        "import main,importlib.util,json; from pathlib import Path; from agent import personal_graph; from api import application; "
        "assert Path(main.__file__).resolve().parent==Path(__import__('os').environ['BJUT_SOURCE_ROOT']).resolve(); "
        "assert importlib.util.find_spec('storage') is None; assert importlib.util.find_spec('local_network') is None; "
        "print(json.dumps({'entry':main.__file__,'graph':personal_graph.__file__,'api':application.__file__}))"],
        cwd=output,env=env,capture_output=True,text=True,timeout=30)
    (output/'installed-imports.json').write_text(imported.stdout,encoding='utf-8')
    assert imported.returncode==0,imported.stderr
    client=httpx.Client(base_url=f'http://127.0.0.1:{port}',trust_env=False,timeout=180)
    process=None
    def start(suffix):
        log=(output/('server-'+suffix+'.log')).open('wb')
        process=subprocess.Popen([str(python),str(harness),'serve'],cwd=output,env=env,
            stdout=log,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        for _ in range(160):
            if process.poll() is not None:raise AssertionError('isolated_server_failed:'+suffix)
            try:
                if client.get('/api/runtime').status_code==200:return process
            except httpx.TransportError:pass
            time.sleep(.25)
        raise AssertionError('isolated_start_timeout')
    def call(method,path,expected=200,**kw):
        response=client.request(method,path,**kw)
        records.append({'method':method,'path':path,'status':response.status_code})
        assert response.status_code==expected,(path,response.status_code,response.text[:500])
        return response
    try:
        process=start('first')
        runtime=call('GET','/api/runtime').json()
        assert runtime['external_allowed'] is False and runtime['local_model_only'] is True
        call('GET','/')
        documents=call('GET','/api/documents').json()
        parent=next(row for row in documents if row['source_kind']=='web')
        parent_id=parent['id'];fingerprint=parent['content_fingerprint']
        call('GET',f'/api/documents/{parent_id}')
        # Generate small real files in the existing offline parser interpreter.
        fixtures=output/'fixtures';fixtures.mkdir(exist_ok=True)
        generator='''from pathlib import Path
from docx import Document
from openpyxl import Workbook
from reportlab.pdfgen.canvas import Canvas
from PIL import Image,ImageDraw,ImageFont
import sys
p=Path(sys.argv[1])
(p/'synthetic.txt').write_text('合成迁移活动的材料费为42元，地点为合成楼208室。仅供隔离验收。',encoding='utf-8')
d=Document();d.add_paragraph('Synthetic migration fee is 42 yuan. Synthetic room 208.');d.save(p/'synthetic.docx')
w=Workbook();s=w.active;s.title='Synthetic';s.append(['Item','Fee']);s.append(['Migration',42]);w.save(p/'synthetic.xlsx')
c=Canvas(str(p/'synthetic.pdf'));c.drawString(30,700,'Synthetic migration fee 42 yuan, physical page 1.');c.showPage();c.drawString(30,700,'Synthetic migration room 208, physical page 2.');c.save()
im=Image.new('RGB',(1100,250),'white');draw=ImageDraw.Draw(im);font=ImageFont.truetype('C:/Windows/Fonts/arial.ttf',40);draw.text((30,40),'Synthetic migration fee: 42 yuan',font=font,fill='black');im.save(p/'synthetic.png')
(p/'original-only.txt').write_bytes(b'Synthetic unparsed original only. '*180000)
'''
        parsed=subprocess.run([str(Path(env['BJUT_PARSER_ROOT'])/'.venv/Scripts/python.exe'),'-c',generator,str(fixtures)],capture_output=True,env=env,timeout=60)
        assert parsed.returncode==0,parsed.stderr.decode(errors='replace')
        assets=[]
        for file in sorted(fixtures.iterdir()):
            result=call('POST',f'/api/p33/documents/{parent_id}/assets/import',202,
                params={'filename':file.name},content=file.read_bytes(),
                headers={'X-Parent-Fingerprint':fingerprint,'Idempotency-Key':uuid4().hex}).json()
            for _ in range(240):
                job=call('GET',f'/api/p33/asset-jobs/{result["job_id"]}').json()
                if job['status'] not in {'queued','running','indexing'}:break
                time.sleep(.5)
            assert job['status'] in {'ready','partial','original_only'},(file.name,job)
            result['filename']=file.name;result['status']=job['status'];assets.append(result)
            original=call('GET',f'/api/p33/assets/{result["asset_id"]}/original')
            assert original.content==file.read_bytes()
            if file.name=='original-only.txt':
                assert job['status']=='original_only'
                continue
            blocks=call('GET',f'/api/p33/assets/{result["asset_id"]}/blocks').json()['blocks']
            assert blocks
            for block in blocks:
                call('GET',f'/api/p33/assets/{result["asset_id"]}/blocks/{block["id"]}',params={'version_id':result['version_id']})
                if block.get('preview'):
                    image=call('GET',f'/api/p33/assets/{result["asset_id"]}/preview/{block["id"]}',params={'version_id':result['version_id']})
                    assert image.content.startswith(b'\x89PNG')
            if file.suffix=='.pdf':
                pdf=call('GET',f'/api/p33/assets/{result["asset_id"]}/pages/2')
                assert pdf.headers['X-PDF-Physical-Page']=='2'
            if file.suffix=='.xlsx':assert any('Synthetic' in b['locator'] for b in blocks)
        call('POST',f'/api/p33/documents/{parent_id}/assets/import',409,
            params={'filename':'stale.txt'},content=b'synthetic',headers={'X-Parent-Fingerprint':'stale'})
        if os.environ.get('BJUT_STAGE3')=='1':
            checked=subprocess.run([str(python),str(project/'backend/tests/stage3_checks.py'),'--state',str(state),'--output',str(output),'--port',str(port)],cwd=output,env=env,capture_output=True,timeout=120)
            (output/'retirement-driver.log').write_bytes(checked.stdout+checked.stderr)
            assert checked.returncode==0,'retirement_checks_failed'
        query='合成迁移活动的材料费是多少？'
        retrieval=call('POST','/api/search',json={'query':query}).json()
        assert retrieval['hits'],retrieval
        prepared=call('POST','/api/p33/conversations/requests',json={'query':query,'client_token':uuid4().hex}).json()
        ids={key:prepared[key] for key in ['thread_id','request_id']}
        answer=call('POST','/api/agent/ask',json={'query':query,**ids}).json()
        (output/'answer.json').write_text(json.dumps(answer,ensure_ascii=False,indent=2),encoding='utf-8')
        assert answer['status']=='ok' and answer['sources'] and '42' in json.dumps(answer['paragraphs']),answer
        assert answer['retrieval']['retrieval_mode']=='hybrid',answer['retrieval']
        thread=prepared['thread_id']
        history=call('GET',f'/api/p33/conversations/{thread}/turns').json()
        call('GET','/api/p33/conversations')
        call('POST','/api/p33/control/shutdown',headers={'X-P33-Control-Token':token})
        process.wait(timeout=45);process=None
        process=start('second')
        after=call('GET',f'/api/p33/conversations/{thread}/turns').json()
        assert after==history
        replay=call('POST','/api/agent/ask',json={'query':query,**ids}).json()
        assert replay['paragraphs']==answer['paragraphs'] and replay['sources']==answer['sources']
        browser=os.environ.get('BJUT_STAGE2_BROWSER_SCRIPT')
        if browser:
            context=output/'browser-context.json'
            context.write_text(json.dumps({'base':str(client.base_url).rstrip('/'),'thread':thread,'parent':parent_id,'assets':assets,'project':str(project),'stage3':os.environ.get('BJUT_STAGE3')=='1'}),encoding='utf-8')
            checked=subprocess.run(['node',browser,str(context)],cwd=output,env=env,capture_output=True,timeout=240)
            (output/'browser-driver.log').write_bytes(checked.stdout+checked.stderr)
            assert checked.returncode==0,'stage2_browser_failed'
        # Retire a parent in the scratch DB and prove stale original/citations are rejected.
        import psycopg
        data=json.loads((state/'prepared.json').read_text('utf-8'))
        with psycopg.connect(host='127.0.0.1',port=pg_port,user='migration_test',dbname=data['database'],autocommit=True) as c:
            c.execute('UPDATE documents SET enabled=0 WHERE id=%s',(parent_id,))
        call('GET',f'/api/p33/assets/{assets[0]["asset_id"]}/original',404)
        stale=call('GET',f'/api/p33/conversations/{thread}/turns').json()
        assert stale!=history
        with psycopg.connect(host='127.0.0.1',port=pg_port,user='migration_test',dbname=data['database'],autocommit=True) as c:
            c.execute('UPDATE documents SET enabled=1 WHERE id=%s',(parent_id,))
        report={'passed':True,'http_checks':len(records),'assets':assets,'model_transport':'synthetic mock',
            'embedding_transport':'synthetic mock with real pgvector','real_supplier_calls':0,
            'restart_history_equal':True,'completed_request_replay':True,'stale_parent_rejected':True,'checks':records}
        (output/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({key:report[key] for key in ['passed','http_checks','real_supplier_calls']}))
    finally:
        if process and process.poll() is None:process.terminate();process.wait(timeout=45)
        client.close()
        (output/'http-partial.json').write_text(json.dumps(records,indent=2),encoding='utf-8')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--python',type=Path,required=True);p.add_argument('--project',type=Path,required=True)
    p.add_argument('--state',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--source',type=Path,required=True)
    p.add_argument('--port',type=int,default=55544);p.add_argument('--pg-port',type=int,default=55543)
    a=p.parse_args();run(a.python.resolve(),a.project.resolve(),a.state.resolve(),a.output.resolve(),a.source.resolve(),a.port,a.pg_port)
