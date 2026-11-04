"""Real HTTP/PG retirement checks against this run's new synthetic personal target."""
import argparse,json
from pathlib import Path
from uuid import uuid4
import httpx,psycopg

def main(state,output,port):
    data=json.loads((state/'prepared.json').read_text('utf-8'));assert data['database'].startswith('bjut_p1_conv_migration_')
    connection=psycopg.connect(host='127.0.0.1',port=55573,user='migration_test',dbname=data['database'],autocommit=True)
    def sentinels():
        return {'faqs':connection.execute('SELECT * FROM faqs ORDER BY id').fetchall(),
                'bindings':connection.execute('SELECT * FROM faq_sources ORDER BY 1,2').fetchall(),
                'disabled':connection.execute('SELECT d.*,s.revision AS state_revision FROM documents d JOIN document_status_state s ON s.document_id=d.id WHERE d.id=2').fetchall()}
    before=sentinels();assert before['faqs'] and before['disabled'][0][-1]==7
    client=httpx.Client(base_url=f'http://127.0.0.1:{port}',trust_env=False,timeout=90);records=[]
    def call(method,path,expected=200,**kw):
        r=client.request(method,path,**kw);records.append({'method':method,'path':path,'status':r.status_code});assert r.status_code==expected,(path,r.status_code,r.text[:200]);return r
    for path in ['/api/faqs','/api/faqs/9001','/api/faq-management','/api/faq-management/9001','/api/faq-management/9001/review-preview','/api/faq-management/previews/old/confirm','/api/document-states/2','/api/document-states/2/preview','/api/document-states/previews/old/confirm','/api/document-states/2/reindex']:
        for method in ['GET','POST','PUT','DELETE']:call(method,path,410,content=b'{not-json')
    assert sentinels()==before
    schema=call('GET','/openapi.json').json();assert not any(p.startswith(('/api/faqs','/api/faq-management','/api/document-states')) for p in schema['paths'])
    catalog=call('GET','/api/document-status').json();assert catalog['faqs']==[]
    assert next(d for d in catalog['documents'] if d['id']==2)['status_revision']==7
    hit=call('POST','/api/search',json={'query':'CLOSED3199'}).json();assert all(x['document_id']!=2 for x in hit['hits'])
    call('POST','/api/document-imports/preview',403,json={'url':'https://www.bjut.edu.cn/synthetic'})
    call('PUT','/api/agent/documents/1/consent',409,json={'allow_external_ai':True,'expected_fingerprint':'0'*64})
    raw='合成独立补充资料，登记编号UPLOAD3199，材料费42元。'.encode()
    preview=call('POST','/api/file-imports/preview',params={'filename':'supplement.txt'},content=raw).json()
    saved=call('POST',f"/api/file-imports/previews/{preview['preview_id']}/confirm").json();did=saved['document_id']
    assert call('GET',f'/api/documents/{did}/original').content==raw
    replacement=call('POST',f'/api/file-updates/documents/{did}/preview',params={'filename':'supplement.md'},content=raw+b' Version 2.').json()['preview']
    call('POST',f"/api/file-updates/previews/{replacement['preview_id']}/confirm")
    assert call('GET',f'/api/documents/{did}/original').content==raw+b' Version 2.'
    query='合成迁移活动材料费是多少？'
    for question in [query,'刚才那项活动在哪里办理？']:
        prepared=call('POST','/api/p33/conversations/requests',json={'query':question,'client_token':uuid4().hex,**({'thread_id':thread} if 'thread' in locals() else {})}).json();thread=prepared['thread_id']
        answer=call('POST','/api/agent/ask',json={'query':question,**{k:prepared[k] for k in ['thread_id','request_id']}}).json()
        assert answer['status'] in {'ok','insufficient'} and all(s.get('document_id')!=2 for s in answer.get('sources',[]))
    assert sentinels()==before
    (output/'retirement-result.json').write_text(json.dumps({'passed':True,'http_checks':len(records),'sentinels_unchanged':True,'disabled_revision':7,'faq_rows':len(before['faqs']),'independent_upload_replace':True,'follow_up':'synthetic model transport','external_rejections':True,'checks':records},indent=2),encoding='utf-8')
    client.close();connection.close()
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--state',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--port',type=int,required=True);a=p.parse_args();main(a.state,a.output,a.port)
