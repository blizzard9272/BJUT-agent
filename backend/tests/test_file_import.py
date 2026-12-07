"""File upload lifecycle and evidence protection use only isolated data on D:."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import hashlib,json,unittest

from fastapi.testclient import TestClient
from ingestion.file_import import FileImportService
from documents.file_documents import MAX_FILE_BYTES, read_original
from api.application import create_app
from retrieval.search import IndexUnavailable, build_index, search
from persistence.storage import connect, get_document, init_db, list_documents
from ingestion.web_import import ImportProblem
from agent.qa import ask
from integrations.llm_client import ModelReply

TEXT='公开资料上传验收说明\n\n文献核验室开放时间为每周三下午，读者应携带校园卡到文献核验室核对公开资料。\n\n文献核验室提供资料目录查询与原件核对服务。'
RAW=TEXT.encode('utf-8')

class FileImportTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'data')
        self.addCleanup(self.temp.cleanup)
        self.db=Path(self.temp.name)/'test.sqlite3';init_db(self.db)
        self.service=FileImportService(self.db)

    def test_cancel_and_preview_leave_no_documents_or_originals(self):
        p=self.service.preview('公开说明.txt',RAW,'公开资料')
        self.assertEqual(p['body'],TEXT);self.assertIsNone(p['published_at'])
        self.assertEqual(p['file_sha256'],hashlib.sha256(RAW).hexdigest())
        self.assertEqual(list_documents(self.db),[])
        self.assertFalse((self.db.parent/'uploads').exists())
        self.service.cancel(p['preview_id'])
        with self.assertRaises(ImportProblem):self.service.confirm(p['preview_id'])

    def test_bom_markdown_and_crlf_preview_keep_original_bytes(self):
        raw=b'\xef\xbb\xbf'+('# Markdown公开说明\r\n\r\n'+TEXT+'\r\n<script>alert(1)</script>').encode()
        p=self.service.preview('公开说明.md',raw,'Markdown公开说明')
        self.assertNotIn('\ufeff',p['body']);self.assertNotIn('\r',p['body'])
        self.assertIn('# Markdown',p['body']);self.assertIn('<script>',p['body'])
        result=self.service.confirm(p['preview_id']);row=get_document(self.db,result['document_id'])
        self.assertEqual(read_original(row,self.db),raw)
        self.assertEqual(row['body'],p['body']);self.assertEqual(row['url'],None)
        self.assertEqual(row['source_kind'],'file');self.assertIsNone(row['published_at'])

    def test_same_confirmation_is_idempotent_even_after_new_service(self):
        p=self.service.preview('资料.txt',RAW,'公开资料')
        first=self.service.confirm(p['preview_id'])
        self.assertEqual(self.service.confirm(p['preview_id']),first)
        self.assertEqual(FileImportService(self.db).confirm(p['preview_id']),first)
        self.assertEqual(len(list_documents(self.db)),1)
        self.assertEqual(len(list((self.db.parent/'uploads').iterdir())),1)

    def test_concurrent_confirm_inserts_once(self):
        p=self.service.preview('资料.txt',RAW,'公开资料')
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda _:self.service.confirm(p['preview_id']),range(2)))
        self.assertEqual(results[0],results[1]);self.assertEqual(len(list_documents(self.db)),1)

    def test_same_filename_never_overwrites_old_file(self):
        p=self.service.preview('资料.txt',RAW,'公开资料');a=self.service.confirm(p['preview_id'])
        p=self.service.preview('资料.txt',RAW+b'\nnew','公开资料');b=self.service.confirm(p['preview_id'])
        first=get_document(self.db,a['document_id']);second=get_document(self.db,b['document_id'])
        self.assertNotEqual(first['id'],second['id']);self.assertNotEqual(first['file_path'],second['file_path'])
        self.assertEqual(read_original(first,self.db),RAW);self.assertEqual(read_original(second,self.db),RAW+b'\nnew')

    def test_latin_text_is_retrievable_but_no_indexable_body_is_rejected(self):
        p=self.service.preview('readme.md',b'# Manuscript\n\nManuscript catalog verification instructions.','Manuscript')
        self.service.confirm(p['preview_id'])
        self.assertTrue(search('Manuscript',self.db)['hits'])
        with self.assertRaises(ImportProblem):self.service.preview('digits.txt',b'123','digits')

    def test_invalid_types_names_sizes_encoding_and_empty_rejected(self):
        for name,raw in [('a.pdf',RAW),('a.markdown',RAW),('a.txt.exe',RAW),('../a.txt',RAW),
                         ('C:\\a.txt',RAW),('a/b.md',RAW),('a.txt:secret',RAW),('a\n.txt',RAW),
                         ('CON.txt',RAW),('a.txt',b''),('a.txt',b'\xef\xbb\xbf \r\n'),('a.txt',b'\xff\xfeab'),
                         ('a.txt',b'a\x00b'),('a.txt',b'abc\x1b'),('a.txt',b'x'*(MAX_FILE_BYTES+1))]:
            with self.subTest(name=name,raw=raw[:10]),self.assertRaises(ImportProblem):self.service.preview(name,raw,'资料')
        self.assertEqual(list_documents(self.db),[])

    def test_expired_preview_cannot_confirm(self):
        p=self.service.preview('资料.txt',RAW,'公开资料')
        self.service.previews[p['preview_id']].created-=1000
        with self.assertRaises(ImportProblem):self.service.confirm(p['preview_id'])
        self.assertEqual(list_documents(self.db),[])

    def test_index_failure_reports_saved_and_can_recover(self):
        def fail(_):raise IndexUnavailable('injected')
        service=FileImportService(self.db,index_builder=fail)
        p=service.preview('资料.txt',RAW,'公开资料');r=service.confirm(p['preview_id'])
        self.assertEqual(r['status'],'saved_index_failed')
        self.assertEqual(read_original(get_document(self.db,r['document_id']),self.db),RAW)
        with self.assertRaises(IndexUnavailable):search('文献核验室',self.db)
        service.indexer.index_builder=build_index
        self.assertEqual(service.reindex(r['document_id'])['index_status'],'ready')
        self.assertTrue(search('文献核验室',self.db)['hits'])

    def test_original_write_failure_rolls_back_and_allows_retry(self):
        p=self.service.preview('资料.txt',RAW,'公开资料')
        with patch('ingestion.file_import.write_original',side_effect=OSError('injected')):
            with self.assertRaises(ImportProblem):self.service.confirm(p['preview_id'])
        self.assertEqual(list_documents(self.db),[])
        self.assertEqual(self.service.confirm(p['preview_id'])['status'],'saved')

    def test_database_failure_removes_only_new_original_and_retries(self):
        p=self.service.preview('资料.txt',RAW,'公开资料')
        with closing(connect(self.db)) as c,c:
            c.execute("CREATE TRIGGER fail_receipt BEFORE INSERT ON file_import_receipts BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(ImportProblem):self.service.confirm(p['preview_id'])
        self.assertEqual(list_documents(self.db),[])
        self.assertEqual(list((self.db.parent/'uploads').iterdir()),[])
        with closing(connect(self.db)) as c,c:c.execute('DROP TRIGGER fail_receipt')
        self.assertEqual(self.service.confirm(p['preview_id'])['status'],'saved')

    def test_generated_filename_collision_does_not_remove_existing_original(self):
        p=self.service.preview('资料.txt',RAW,'公开资料')
        d=self.service.previews[p['preview_id']].document
        path=self.db.parent/'uploads'/d['file_path'];path.parent.mkdir();path.write_bytes(b'keep-existing')
        with self.assertRaises(ImportProblem):self.service.confirm(p['preview_id'])
        self.assertEqual(path.read_bytes(),b'keep-existing');self.assertEqual(list_documents(self.db),[])

    def test_changed_missing_disabled_or_unsafe_original_blocks_source(self):
        p=self.service.preview('资料.txt',RAW,'公开资料');r=self.service.confirm(p['preview_id'])
        original=get_document(self.db,r['document_id']);path=self.db.parent/'uploads'/original['file_path']
        path.write_bytes(RAW+b'changed')
        with self.assertRaises(IndexUnavailable):search('文献核验室',self.db)
        path.write_bytes(RAW);self.assertTrue(search('文献核验室',self.db)['hits'])
        path.unlink()
        with self.assertRaises(IndexUnavailable):search('文献核验室',self.db)
        path.write_bytes(RAW)
        for value in ['../test.sqlite3',str(self.db),'a.txt']:
            with closing(connect(self.db)) as c,c:c.execute('UPDATE documents SET file_path=?',(value,))
            with self.assertRaises(IndexUnavailable):search('文献核验室',self.db)
            with self.assertRaises(ValueError):read_original(get_document(self.db,r['document_id']),self.db)
        with closing(connect(self.db)) as c,c:c.execute('UPDATE documents SET file_path=?,enabled=0',(original['file_path'],))
        self.assertEqual(search('文献核验室',self.db)['hits'],[])

    def test_file_evidence_can_be_cited_and_rechecked_without_model_provider(self):
        p=self.service.preview('资料.txt',RAW,'公开资料');self.service.confirm(p['preview_id'])
        class FakeModel:
            def generate(_,messages):
                return ModelReply(content=json.dumps({'paragraphs':[{'text':'文献核验室开放时间为每周三下午。','source_ids':[1]}],'unknowns':[]}),model='simulated',usage={})
        r=ask('文献核验室',self.db,FakeModel())
        self.assertEqual(r['status'],'ok');self.assertEqual(r['sources'][0]['source_kind'],'file')
        self.assertIsNone(r['sources'][0]['url']);self.assertTrue(r['sources'][0]['download_url'].endswith('/original'))
        self.assertIn('正文第',r['sources'][0]['locator'])
        class ChangeDuringGeneration(FakeModel):
            def generate(_,messages):
                row=get_document(self.db,1);(self.db.parent/'uploads'/row['file_path']).write_bytes(b'changed')
                return super().generate(messages)
        failed=ask('文献核验室',self.db,ChangeDuringGeneration())
        self.assertEqual(failed['error_code'],'sources_changed');self.assertEqual(failed['sources'],[])

    def test_http_upload_download_no_client_paths_or_payload_changes(self):
        with TestClient(create_app(self.db,file_service=self.service)) as client:
            p=client.post('/api/file-imports/preview',params={'filename':'资料.txt','title':'公开资料'},content=RAW,headers={'content-type':'application/octet-stream'}).json()
            r=client.post('/api/file-imports/previews/'+p['preview_id']+'/confirm',json={'body':'tampered','file_path':'C:/secret'}).json()
            original=client.get(f'/api/documents/{r["document_id"]}/original')
            self.assertEqual(original.content,RAW);self.assertIn('attachment',original.headers['content-disposition'])
            self.assertEqual(original.headers['x-content-type-options'],'nosniff')
            detail=client.get(f'/api/documents/{r["document_id"]}').json()
            self.assertEqual(detail['body'],p['body']);self.assertIsNone(detail['file_path'])
            self.assertEqual(detail['file_name'],'资料.txt')
            self.assertEqual(client.get('/api/documents/999/original').status_code,404)
            self.assertEqual(client.get('/api/documents/1/original?path=C:/secret').status_code,400)
            self.assertEqual(client.post('/api/file-imports/preview',params={'filename':'../a.txt'},content=RAW).status_code,400)
            self.assertEqual(client.post('/api/file-imports/preview',params={'filename':'a.txt'},content=b'x'*(MAX_FILE_BYTES+1)).status_code,413)
            self.assertEqual(client.post('/api/file-imports/preview',params={'filename':'a.txt','path':'C:/secret'},content=RAW).status_code,400)

    def test_stream_without_length_is_bounded_and_download_refuses_changed_original(self):
        with TestClient(create_app(self.db,file_service=self.service)) as client:
            stream=(b'x'*65536 for _ in range(17))
            self.assertEqual(client.post('/api/file-imports/preview',params={'filename':'a.txt'},content=stream).status_code,413)
            p=self.service.preview('资料.txt',RAW,'公开资料');r=self.service.confirm(p['preview_id'])
            row=get_document(self.db,r['document_id'])
            (self.db.parent/'uploads'/row['file_path']).write_bytes(b'changed')
            self.assertEqual(client.get(f'/api/documents/{r["document_id"]}/original').status_code,409)

if __name__=='__main__':unittest.main()
