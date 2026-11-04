"""Physical page identity, bounded parsing and native page projection, isolated on D:."""
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from pypdf import PdfReader,PdfWriter
from pypdf.generic import DecodedStreamObject,NameObject
from ingestion.file_import import FileImportService
from documents.file_documents import read_original, file_fingerprint
from documents.pdf_documents import extract_pdf, document_pages, MAX_PAGE_STREAM
from api.application import create_app
from retrieval.search import build_index, search, IndexUnavailable
from persistence.storage import init_db, connect, get_document, list_documents
from agent.qa import ask, identity
from integrations.llm_client import ModelReply
from ingestion.web_import import ImportProblem

SAMPLES=Path(__file__).resolve().parent/'fixtures/pdf'
RAW=(SAMPLES/'中文分页核验-20240101.pdf').read_bytes()


class PDFImportTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'data');self.addCleanup(self.temp.cleanup)
        self.db=Path(self.temp.name)/'test.sqlite3';init_db(self.db);self.files=FileImportService(self.db)

    def saved(self):
        p=self.files.preview('核验20240101.pdf',RAW);result=self.files.confirm(p['preview_id'])
        self.assertEqual(result['status'],'saved');return p,result['document_id']

    def test_physical_pages_empty_page_and_missing_date(self):
        p=self.files.preview('20240101.pdf',RAW)
        self.assertEqual([x['page_number'] for x in p['pages']],[1,2,3,4]);self.assertEqual(p['pages'][1]['body'],'')
        self.assertIn('海棠',p['pages'][2]['body']);self.assertIsNone(p['published_at']);self.assertIsNone(p['url'])
        self.assertIn('2；',p['warnings'][-1]);self.assertEqual(list_documents(self.db),[])
        self.assertFalse((self.db.parent/'uploads').exists())
        writer=PdfWriter();source=PdfReader(BytesIO(RAW));image=PdfReader(SAMPLES/'scanned-image.pdf')
        writer.add_page(source.pages[0]);writer.add_page(image.pages[0]);writer.add_page(source.pages[2])
        mixed=BytesIO();writer.write(mixed)
        snapshot=extract_pdf(mixed.getvalue())
        self.assertEqual(snapshot[1],{'page_number':2,'body':''});self.assertIn('海棠',snapshot[2]['body'])

    def test_cancel_does_not_write(self):
        p=self.files.preview('a.pdf',RAW);self.files.cancel(p['preview_id'])
        with self.assertRaises(ImportProblem):self.files.confirm(p['preview_id'])
        self.assertEqual(list_documents(self.db),[])

    def test_confirmation_snapshot_bytes_idempotency_restart_same_name(self):
        p,id=self.saved();row=get_document(self.db,id)
        self.assertEqual(read_original(row,self.db),RAW);self.assertEqual(document_pages(row),p['pages'])
        self.assertEqual(row['body'],p['body']);self.assertEqual(file_fingerprint(row),row['content_fingerprint'])
        self.assertEqual(FileImportService(self.db).confirm(p['preview_id'])['document_id'],id)
        q=self.files.preview('核验20240101.pdf',RAW);other=self.files.confirm(q['preview_id'])['document_id']
        self.assertNotEqual(get_document(self.db,other)['file_path'],row['file_path'])
        self.assertEqual(read_original(row,self.db),RAW)

    def test_retrieval_never_crosses_pages_or_renumbers(self):
        _,id=self.saved()
        with closing(connect(self.db)) as c:
            rows=[dict(r) for r in c.execute('SELECT * FROM chunks')]
        self.assertEqual([r['page_number'] for r in rows],[1,3,4])
        for word,page in [('玉兰',1),('海棠',3),('梧桐',4)]:
            hit=search(word,self.db)['hits'][0];self.assertEqual(hit['page_number'],page)
            self.assertEqual(hit['view_url'],f'/api/documents/{id}/pages/{page}')
            self.assertTrue(hit['locator'].startswith(f'第{page}页；'))

    def test_invalid_encrypted_empty_page_limit_and_bytes_rejected(self):
        for name in ['broken.pdf','encrypted.pdf','scanned-empty.pdf','scanned-image.pdf','too-many-pages.pdf','oversize.pdf']:
            data=(b'%PDF-'+b'x'*(5*1024*1024)) if name=='oversize.pdf' else (SAMPLES/name).read_bytes()
            with self.subTest(name=name),self.assertRaises(ImportProblem):self.files.preview(name,data)
        self.assertEqual(list_documents(self.db),[])

    def test_character_limit(self):
        writer=PdfWriter();page=writer.add_blank_page(595,842)
        stream=DecodedStreamObject();stream.set_data(b'BT /F1 12 Tf ('+b'a'*100001+b') Tj ET')
        page[NameObject('/Contents')]=stream;out=BytesIO();writer.write(out)
        with self.assertRaisesRegex(ValueError,'十万'):extract_pdf(out.getvalue())

    def test_exact_page_limit_keeps_physical_number(self):
        writer=PdfWriter();source=PdfReader(BytesIO(RAW))
        for _ in range(49):writer.add_blank_page(595,842)
        writer.add_page(source.pages[2]);out=BytesIO();writer.write(out)
        pages=extract_pdf(out.getvalue());self.assertEqual(len(pages),50)
        self.assertEqual(pages[-1]['page_number'],50);self.assertIn('海棠',pages[-1]['body'])

    def test_expanded_stream_limit(self):
        writer=PdfWriter();page=writer.add_blank_page(595,842)
        stream=DecodedStreamObject();stream.set_data(b' '* (MAX_PAGE_STREAM+1))
        page[NameObject('/Contents')]=stream.flate_encode();out=BytesIO();writer.write(out)
        with self.assertRaises(ValueError):extract_pdf(out.getvalue())

    def test_parser_timeout_is_clear(self):
        import subprocess
        with patch('documents.pdf_documents.subprocess.run',side_effect=subprocess.TimeoutExpired('extract',20)):
            with self.assertRaisesRegex(ValueError,'20秒'):extract_pdf(RAW+b'\n% timeout probe')

    def test_page_projection_corresponds_to_original_physical_page(self):
        _,id=self.saved()
        with TestClient(create_app(self.db)) as client:
            full=client.get(f'/api/documents/{id}/original');self.assertEqual(full.content,RAW)
            for number in [1,2,3,4]:
                response=client.get(f'/api/documents/{id}/pages/{number}');self.assertEqual(response.status_code,200)
                self.assertEqual(response.headers['x-pdf-physical-page'],str(number))
                self.assertEqual(response.headers['content-type'],'application/pdf')
                reader=PdfReader(BytesIO(response.content));self.assertEqual(len(reader.pages),1)
                self.assertEqual(reader.pages[0].extract_text(),PdfReader(BytesIO(RAW)).pages[number-1].extract_text())
            for page in [0,5,-1]:self.assertEqual(client.get(f'/api/documents/{id}/pages/{page}').status_code,404)
            self.assertEqual(client.get(f'/api/documents/{id}/pages/3?path=C:/secret').status_code,400)
            self.assertEqual(client.get('/api/documents/999/pages/1').status_code,404)

    def test_snapshot_page_tampering_invalidates_download_and_search(self):
        _,id=self.saved();row=get_document(self.db,id);pages=document_pages(row)
        pages[2]['page_number']=2
        with closing(connect(self.db)) as c,c:c.execute('UPDATE documents SET pages_json=? WHERE id=?',(json.dumps(pages),id))
        with self.assertRaises(IndexUnavailable):search('海棠',self.db)
        with TestClient(create_app(self.db)) as client:
            self.assertEqual(client.get(f'/api/documents/{id}/original').status_code,409)
            self.assertEqual(client.get(f'/api/documents/{id}/pages/3').status_code,409)

    def test_chunk_page_tampering_invalidates_index(self):
        self.saved()
        with closing(connect(self.db)) as c,c:c.execute('UPDATE chunks SET page_number=2 WHERE page_number=3')
        with self.assertRaises(IndexUnavailable):search('海棠',self.db)
        build_index(self.db);self.assertEqual(search('海棠',self.db)['hits'][0]['page_number'],3)

    def test_original_tampering_invalidates(self):
        _,id=self.saved();row=get_document(self.db,id)
        (self.db.parent/'uploads'/row['file_path']).write_bytes(RAW+b'changed')
        with self.assertRaises(IndexUnavailable):search('海棠',self.db)

    def test_index_failure_and_recovery_without_reupload(self):
        def fail(_):raise IndexUnavailable('injected')
        files=FileImportService(self.db,index_builder=fail);p=files.preview('a.pdf',RAW);result=files.confirm(p['preview_id'])
        self.assertEqual(result['status'],'saved_index_failed')
        restored=FileImportService(self.db);self.assertEqual(restored.reindex(result['document_id'])['status'],'saved')
        self.assertEqual(search('海棠',self.db)['hits'][0]['page_number'],3)
        self.assertEqual(len(list_documents(self.db)),1)

    def test_simulated_answer_binds_page_and_rechecks_after_model(self):
        self.saved();db=self.db
        class Model:
            def generate(self,messages):
                data=json.loads(messages[-1]['content']);self_item=data['evidence'][0]
                assert self_item['page_number']==3
                return ModelReply(content=json.dumps({'paragraphs':[{'text':'开放时间为每周四下午。','source_ids':[1]}],'unknowns':[]}),usage={},model='simulated')
        answer=ask('海棠',db,Model());self.assertEqual(answer['status'],'ok');self.assertEqual(answer['sources'][0]['page_number'],3)
        source=answer['sources'][0];self.assertNotEqual(identity(source),identity(source|{'page_number':2}))
        class Changed(Model):
            def generate(self,messages):
                with closing(connect(db)) as c,c:c.execute('UPDATE chunks SET page_number=2 WHERE page_number=3')
                return super().generate(messages)
        answer=ask('海棠',db,Changed());self.assertEqual(answer['error_code'],'sources_changed');self.assertEqual(answer['sources'],[])

    def test_real_http_contract_detail_and_preview(self):
        with TestClient(create_app(self.db)) as c:
            p=c.post('/api/file-imports/preview?filename=known.pdf',content=RAW,headers={'Content-Type':'application/pdf'}).json()
            self.assertEqual(p['pages'][2]['page_number'],3)
            result=c.post('/api/file-imports/previews/'+p['preview_id']+'/confirm').json()
            d=c.get('/api/documents/'+str(result['document_id'])).json()
            self.assertEqual(d['pages'],p['pages']);self.assertIsNone(d['file_path']);self.assertNotIn('pages_json',d)

if __name__=='__main__':unittest.main()
