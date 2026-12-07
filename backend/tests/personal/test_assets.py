"""Attachment boundary checks; real format/PG acceptance is a separate isolated run."""
from pathlib import Path
import sys,json,zipfile
import pytest
HOME=Path(__file__).resolve().parents[1]
from parsing.asset_parser import Parser, inspect_zip
from documents.asset_service import filename
from persistence import asset_store

@pytest.mark.parametrize('name',['../x.pdf','a/b.docx','a\\b.xls','con.jpg','a.exe','.pdf','a.pdf '])
def test_invalid_name(name):
    with pytest.raises(ValueError):filename(name)

@pytest.mark.parametrize('name',['通知.pdf','附件.doc','表格.xlsx','图像.jpg'])
def test_supported_name(name):assert filename(name)==name

def test_signature_and_macro_rejected(tmp_path):
    p=tmp_path/'renamed.pdf';p.write_bytes(b'<html>login</html>')
    with pytest.raises(ValueError,match='asset_pdf_signature_invalid'):Parser(tmp_path/'out').parse(p,p.name)
    p=tmp_path/'macro.docx'
    with zipfile.ZipFile(p,'w') as z:z.writestr('word/document.xml','<x/>');z.writestr('word/vbaProject.bin',b'bad')
    with pytest.raises(ValueError,match='asset_macro_document_rejected'):inspect_zip(p)

def test_html_text_is_inert_and_merged_cells_preserved(tmp_path):
    p=tmp_path/'a.html';p.write_text('<script>alert(1)</script><table><tr><th colspan="2">合并表头</th></tr><tr><td>人数</td><td>17人</td></tr></table>',encoding='utf-8')
    result=Parser(tmp_path/'out').parse(p,p.name)
    assert 'alert' not in result['body'] and '17人' in result['body']
    assert result['blocks'][0]['table']['cells'][0]['colspan']==2

def test_manifest_tampering_fails():
    value={'body':'原文'};row={'manifest_json':asset_store.encode(value),'manifest_sha256':asset_store.digest(value)}
    assert asset_store.manifest(row)==value
    row['manifest_json']='{"body":"changed"}'
    with pytest.raises(ValueError,match='asset_manifest_changed'):asset_store.manifest(row)


@pytest.mark.parametrize('fault', [None, 'parent_version', 'parent_revision', 'raw', 'manifest', 'body', 'inactive'])
def test_library_batch_validation_preserves_attachment_checks(tmp_path, monkeypatch, fault):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from hashlib import sha256
    target = tmp_path / 'target.pg.json'
    raw = b'original'
    body = 'synthetic attachment body'
    parsed = {'body': body}
    row = dict(id='b'*32, asset_id='a'*32, parent_document_id=1,
               child_document_id=2, current_version='b'*32, status='ready',
               parent_fingerprint='fp', asset_parent_fingerprint='fp',
               parent_status_revision=0, current_parent_revision=0,
               raw_path='original.bin', original_size=len(raw),
               original_sha256=sha256(raw).hexdigest(),
               manifest_json=asset_store.encode(parsed), manifest_sha256=asset_store.digest(parsed))
    documents = {1: dict(id=1, enabled=True, source_kind='web', content_fingerprint='fp'),
                 2: dict(id=2, enabled=True, body=body, file_sha256=sha256(body.encode()).hexdigest())}
    path = asset_store.path_for(target, row['asset_id'], row['id'], row['raw_path'])
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    if fault == 'parent_version': row['asset_parent_fingerprint'] = 'changed'
    if fault == 'parent_revision': row['current_parent_revision'] = 1
    if fault == 'raw': path.write_bytes(b'tampered')
    if fault == 'manifest': row['manifest_sha256'] = 'changed'
    if fault == 'body': documents[2]['body'] = 'changed'
    if fault == 'inactive': documents[1]['enabled'] = False
    result = SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: [row]))
    connection = SimpleNamespace(exec_driver_sql=lambda query: result)
    monkeypatch.setattr(asset_store, 'available', lambda target: True)
    monkeypatch.setattr(asset_store, 'policy', lambda target: {'data_domain': 'internal_personal', 'external_allowed': False})
    monkeypatch.setattr(asset_store, 'engine_for', lambda target: SimpleNamespace(connect=lambda: nullcontext(connection)))
    assert asset_store.validated_child_ids(target, documents) == ({2}, {2} if fault is None else set())

def test_path_traversal_fails(tmp_path):
    with pytest.raises(ValueError,match='asset_path_invalid'):asset_store.path_for(tmp_path/'a.pg.json','a'*32,'b'*32,'../outside')

def test_vector_failure_reports_keyword_degradation(monkeypatch):
    from agent import grounded_qa; from retrieval import search as retrieval; from integrations import local_model; from retrieval import hybrid_search
    from integrations.llm_client import ModelError
    monkeypatch.setattr(retrieval,'load_snapshot',lambda *_:({}, {}, [], []))
    monkeypatch.setattr(hybrid_search,'dense_candidates',lambda *_:(_ for _ in ()).throw(ModelError('local_retrieval_uncertain')))
    result=grounded_qa.search_and_read('合成附件中的人数',None,use_vectors=True)
    assert result['output']['retrieval_mode']=='bm25'
    assert result['output']['embedding_status']=='degraded'
    assert result['retrieval_pipeline'][0]['mode']=='bm25_document'
    assert not result['local']

def test_exact_filename_boundary_and_ambiguity(monkeypatch):
    rows=[{'original_name':'青竹.doc','child_document_id':1,'parent_title':'合成通知甲'},
          {'original_name':'青竹.docx','child_document_id':2,'parent_title':'合成通知甲'}]
    class Result:
        def mappings(self):return self
        def all(self):return rows
    class Connection:
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def exec_driver_sql(self,*_):return Result()
    class Engine:
        def connect(self):return Connection()
    monkeypatch.setattr(asset_store,'available',lambda *_:True)
    monkeypatch.setattr(asset_store,'engine_for',lambda *_:Engine())
    assert asset_store.requested_ids('synthetic','青竹.docx的要求')==[2]
    rows.append({'original_name':'青竹.docx','child_document_id':3,'parent_title':'合成通知乙'})
    assert asset_store.requested_ids('synthetic','青竹.docx的要求')==[]
    assert asset_store.requested_ids('synthetic','《合成通知乙》的青竹.docx的要求')==[3]
    assert asset_store.requested_ids('synthetic','《合成通知甲》和《合成通知乙》的青竹.docx的要求')==[]

def test_requested_answer_table_is_checked():
    from agent.grounded_qa import presentation_warnings
    assert presentation_warnings('整理成表格',{'paragraphs':[{'text':'材料费42元。'}]})
    assert not presentation_warnings('整理成表格',{'paragraphs':[{'text':'| 项目 | 内容 |\n| --- | --- |\n| 材料费 | 42元 |'}]})
    assert not presentation_warnings('材料费是多少',{'paragraphs':[{'text':'42元。'}]})

def test_long_positioned_attachment_with_filename_absent_from_body_remains_readable():
    from agent.grounded_qa import select_sections, MAX_SECTION_CHARS
    body='\n\n'.join(f'## b{i:04d} · 物理第{i}页\n'+('合成的办理规则和适用对象。'*60) for i in range(1,10))
    reads=select_sections(body,'请介绍附件“另一个文件名.pdf”的主要内容')
    assert reads and sum(len(text) for text,_,_ in reads)<=MAX_SECTION_CHARS
    assert all(text in body and not complete for text,_,complete in reads)
    assert all(strategy=='bounded_attachment_blocks' for _,strategy,_ in reads)

def test_generic_file_api_cannot_bypass_asset_binding(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from api.asset_api import install_read_guard
    app=FastAPI()
    @app.get('/api/documents/{did}/original')
    def original(did:int):return {'ordinary':True}
    @app.post('/api/file-updates/documents/{did}/preview')
    def update(did:int):return {'modified':True}
    monkeypatch.setattr(asset_store,'child_version',lambda _,did:{'id':'synthetic'} if did==2 else None)
    monkeypatch.setattr(asset_store,'validate_child',lambda *_:(_ for _ in ()).throw(ValueError('asset_parent_changed')))
    install_read_guard(app,SimpleNamespace(target=None))
    with TestClient(app) as client:
        assert client.get('/api/documents/1/original').status_code==200
        assert client.get('/api/documents/2/original').json()['detail']['code']=='asset_parent_changed'
        assert client.post('/api/file-updates/documents/2/preview').json()['detail']['code']=='asset_derived_readonly'
