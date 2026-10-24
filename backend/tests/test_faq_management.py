"""FAQ maintenance acceptance: real SQLite/originals, no network/provider."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from main import create_app
from storage import connect, get_document
from ingestion import DocumentInput, import_documents
from file_import import FileImportService
from file_update import FileUpdateService
from document_status import DocumentStatusService
from faq_management import FAQService, SaveFAQ
from web_import import ImportProblem


class FAQManagementTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'BJUT_EMBEDDING_ENABLED':'false', 'DASHSCOPE_API_KEY':'', 'BJUT_EMBEDDING_API_KEY':''}))
        self.forbidden = self.enterContext(patch('llm_client.BailianClient.generate', side_effect=AssertionError('provider forbidden')))
        self.embed = self.enterContext(patch('embedding_client.EmbeddingClient.embed', side_effect=AssertionError('provider forbidden')))
        self.temp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'data')
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name)/'test.sqlite3'
        self.body = '紫藤档案核验：办理地点为东楼，需携带白色登记册。\n\n隔离技术验收，不代表学校实际规定。'
        import_documents([DocumentInput(title='核验资料', body=self.body, url='https://www.bjut.edu.cn/faq-test.htm', published_at=None)], self.db)
        files = FileImportService(self.db)
        for name, raw in [('说明.txt', self.body.encode()), ('说明.md', ('# 标题\n\n'+self.body).encode()),
                          ('说明.pdf', (Path(__file__).parent/'fixtures/pdf/中文分页核验-20240101.pdf').read_bytes())]:
            files.confirm(files.preview(name, raw)['preview_id'])
        self.client = TestClient(create_app(self.db))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.service = FAQService(self.db)

    def tearDown(self):
        self.forbidden.assert_not_called()
        self.embed.assert_not_called()

    def source(self, did=1, page=None):
        d = self.service.candidate(did)
        text = d['pages'][page-1]['body'] if page else d['body']
        return {k: d[k] for k in ('reviewed_fingerprint','status_revision','content_revisions')} | {
            'document_id': did, 'excerpt': text.split('\n\n')[0], 'page_number': page}

    def payload(self, *dids, row=None, question='测试问题', answer='标准答案'):
        return {'request_id': uuid4().hex, 'expected_version': row['version'] if row else None,
            'question': question, 'answer': answer, 'sources': [self.source(d,3 if d==4 else None) for d in (dids or (1,))]}

    def save(self, payload=None, row=None):
        result = self.client.request('PUT' if row else 'POST', '/api/faq-management'+(f'/{row["id"]}' if row else ''), json=payload or self.payload(row=row))
        self.assertEqual(result.status_code,200,result.text)
        return result.json()

    def preview(self,row):
        response = self.client.post(f'/api/faq-management/{row["id"]}/review-preview',json={'expected_version':row['version']})
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def enable(self,row):
        p=self.preview(row)
        response=self.client.post(f'/api/faq-management/previews/{p["preview_id"]}/confirm')
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def assert_hidden(self,fid):
        response=self.client.get(f'/api/faqs/{fid}')
        self.assertEqual(response.status_code,409,response.text)
        self.assertNotIn('answer',response.json())
        self.assertNotIn(fid,[r['id'] for r in self.client.get('/api/faqs').json()])

    def test_draft_review_frontend_all_source_kinds(self):
        for did in (1,2,3,4):
            row=self.save(self.payload(did,question=f'问题{did}'))
            self.assertEqual(row['review_status'],'pending');self.assertIsNone(row['reviewed_at'])
            self.assert_hidden(row['id']);row=self.enable(row)
            data=self.client.get(f'/api/faqs/{row["id"]}').json()
            self.assertEqual(data['version'],row['version']);s=data['sources'][0]
            self.assertEqual(s['document_id'],did)
            if did==1:self.assertEqual(s['url'],'https://www.bjut.edu.cn/faq-test.htm')
            else:self.assertEqual(s['download_url'],f'/api/documents/{did}/original');self.assertIsNone(s['url'])
            if did==4:
                self.assertEqual(s['page_number'],3);self.assertTrue(s['locator'].startswith('第3页；'))
                response=self.client.get(s['view_url']);self.assertEqual(response.status_code,200)
                self.assertEqual(response.headers['x-pdf-physical-page'],'3')

    def test_multiple_sources_all_required(self):
        row=self.enable(self.save(self.payload(1,2,3,4)))
        self.assertEqual(len(self.client.get(f'/api/faqs/{row["id"]}').json()['sources']),4)
        DocumentStatusService(self.db).confirm(DocumentStatusService(self.db).preview(3,False)['preview_id'])
        self.assert_hidden(row['id'])

    def test_answer_edit_clears_review_and_old_preview(self):
        row=self.save();old=self.preview(row);row=self.enable(row)
        edited=self.save(self.payload(row=row,answer='新答案'),row=row)
        self.assertNotEqual(row['version'],edited['version']);self.assertIsNone(edited['reviewed_at']);self.assert_hidden(row['id'])
        self.assertEqual(self.client.post(f'/api/faq-management/previews/{old["preview_id"]}/confirm').status_code,409)
        enabled=self.enable(edited);self.assertEqual(enabled['answer'],'新答案')
        catalog=self.client.get('/api/document-status').json()['faqs'][0]
        self.assertEqual(catalog['version'],enabled['version']);self.assertNotEqual(catalog['version'],row['version'])

    def test_replace_sources_pauses_answer(self):
        row=self.enable(self.save());row=self.save(self.payload(2,row=row),row=row)
        self.assert_hidden(row['id']);self.assertEqual(row['sources'][0]['document_id'],2)

    def test_question_edit_pauses_answer(self):
        row=self.enable(self.save());row=self.save(self.payload(row=row,question='新问题'),row=row)
        self.assert_hidden(row['id']);self.assertIsNone(row['reviewed_at'])

    def test_cancel_review_does_not_approve(self):
        row=self.save();p=self.preview(row)
        self.client.delete(f'/api/faq-management/previews/{p["preview_id"]}')
        self.assertEqual(self.client.post(f'/api/faq-management/previews/{p["preview_id"]}/confirm').status_code,410)
        self.assertEqual(self.service.get(row['id']),row)

    def test_empty_and_forged_fields_rejected(self):
        for key,value in [('question','  '),('answer','\n'),('sources',[]),('url','https://evil.example/')]:
            body=self.payload();body[key]=value
            self.assertEqual(self.client.post('/api/faq-management',json=body).status_code,422)
        for key,value in [('url','https://evil.example/'),('download_url','file:///bad'),('locator','伪造'),('file_path','../x')]:
            body=self.payload();body['sources'][0][key]=value
            self.assertEqual(self.client.post('/api/faq-management',json=body).status_code,422)
        self.assertEqual(self.service.list(),[])

    def test_non_contiguous_or_wrong_page_rejected(self):
        for did,page in [(1,None),(4,3)]:
            body=self.payload(did);body['sources'][0]['excerpt']='不存在的摘录'
            self.assertEqual(self.client.post('/api/faq-management',json=body).status_code,409)
        body=self.payload(4);body['sources'][0]['page_number']=2
        self.assertEqual(self.client.post('/api/faq-management',json=body).status_code,409)
        body=self.payload(2);body['sources'][0]['page_number']=1
        self.assertEqual(self.client.post('/api/faq-management',json=body).status_code,409)

    def test_duplicate_question_normalized(self):
        self.save(self.payload(question='HELLO  世界'))
        response=self.client.post('/api/faq-management',json=self.payload(question='ｈｅｌｌｏ 世界'))
        self.assertEqual(response.status_code,409);self.assertEqual(response.json()['detail']['code'],'duplicate_question')

    def test_duplicate_source_rejected(self):
        p=self.payload(1,1)
        self.assertEqual(self.client.post('/api/faq-management',json=p).status_code,400)

    def test_double_save_and_restart_receipt(self):
        body=self.payload();row=self.save(body)
        again=FAQService(self.db).save(None,SaveFAQ.model_validate(body));self.assertEqual(again,row)
        self.assertEqual(len(self.service.list()),1)
        body['answer']='不同内容'
        self.assertEqual(self.client.post('/api/faq-management',json=body).status_code,409)

    def test_old_form_and_receipt_conflicts(self):
        body=self.payload();row=self.save(body);old=self.payload(row=row)
        self.save(self.payload(row=row,answer='编辑2'),row=row)
        self.assertEqual(self.client.put(f'/api/faq-management/{row["id"]}',json=old).status_code,409)
        self.assertEqual(self.client.post('/api/faq-management',json=body).status_code,409)

    def test_simultaneous_new_duplicate_creates_once(self):
        p=self.payload()
        def run(_):
            try:return FAQService(self.db).save(None,SaveFAQ.model_validate(p))['id']
            except ImportProblem as e:return e.code
        with ThreadPoolExecutor(max_workers=2) as pool:result=list(pool.map(run,range(2)))
        self.assertEqual(result,[1,1]);self.assertEqual(len(self.service.list()),1)

    def test_independent_concurrent_edits_only_one_wins(self):
        row=self.save();requests=[self.payload(row=row,answer=f'编辑{i}') for i in range(2)]
        def run(p):
            try:return FAQService(self.db).save(row['id'],SaveFAQ.model_validate(p))['answer']
            except ImportProblem as e:return e.code
        with ThreadPoolExecutor(max_workers=2) as pool:result=list(pool.map(run,requests))
        self.assertEqual(result.count('stale_form'),1)

    def test_review_replay_idempotent_and_superseded(self):
        row=self.save();p=self.preview(row);url=f'/api/faq-management/previews/{p["preview_id"]}/confirm'
        approved=self.client.post(url).json();self.assertEqual(self.client.post(url).json(),approved)
        edited=self.save(self.payload(row=approved,answer='新修订'),row=approved);self.enable(edited)
        self.assertEqual(self.client.post(url).status_code,409)

    def test_review_preview_expires(self):
        p=self.preview(self.save())
        with closing(connect(self.db)) as c,c:c.execute("UPDATE faq_review_previews SET expires_at='2000-01-01T00:00:00+00:00'")
        self.assertEqual(self.client.post(f'/api/faq-management/previews/{p["preview_id"]}/confirm').status_code,410)

    def test_disabled_and_restore_do_not_revive_previews_or_forms(self):
        row=self.save();p=self.preview(row);old=self.payload(row=row)
        service=DocumentStatusService(self.db)
        for enabled in (False,True):service.confirm(service.preview(1,enabled)['preview_id'])
        self.assert_hidden(row['id']);self.assertEqual(self.client.post(f'/api/faq-management/previews/{p["preview_id"]}/confirm').status_code,409)
        self.assertEqual(self.client.put(f'/api/faq-management/{row["id"]}',json=old).status_code,409)
        current=self.service.get(row['id']);current=self.save(self.payload(row=current),row=current);self.enable(current)

    def test_source_versions_and_fingerprints_not_trusted(self):
        for field,value in [('reviewed_fingerprint','0'*64),('status_revision',1),('content_revisions',[2,3])]:
            p=self.payload();p['sources'][0][field]=value
            self.assertEqual(self.client.post('/api/faq-management',json=p).status_code,409)

    def test_missing_original_blocks_save_review_and_public_read(self):
        for did in (2,3,4):
            p=self.payload(did,question=f'原件{did}');row=self.save(p);review=self.preview(row)
            file=get_document(self.db,did);path=self.db.parent/'uploads'/file['file_path'];raw=path.read_bytes();path.unlink()
            try:
                self.assertEqual(self.client.post('/api/faq-management',json=self.payload(1,question='临时')|{'sources':p['sources']}).status_code,409)
                self.assertEqual(self.client.post(f'/api/faq-management/previews/{review["preview_id"]}/confirm').status_code,409)
                self.assert_hidden(row['id'])
            finally:path.write_bytes(raw)
            approved=self.enable(self.service.get(row['id']));path.write_bytes(b'corrupted')
            try:
                self.assert_hidden(row['id'])
                self.assertFalse(next(r for r in self.client.get('/api/document-status').json()['faqs'] if r['id']==row['id'])['available'])
            finally:path.write_bytes(raw)

    def test_file_replacement_invalidates_faq_and_review(self):
        row=self.enable(self.save(self.payload(2)));service=FileUpdateService(self.db)
        p=service.preview(2,'新版.md',b'# New\n\nreplacement body')
        service.confirm(p['preview']['preview_id']);self.assert_hidden(row['id'])
        current=self.service.get(row['id']);self.assertEqual(current['review_status'],'pending');self.assertIsNone(current['reviewed_at'])

    def test_transaction_failure_rolls_back_every_binding(self):
        row=self.enable(self.save())
        with closing(connect(self.db)) as c,c:c.execute("CREATE TRIGGER fail_faq_evidence BEFORE INSERT ON faq_evidence BEGIN SELECT RAISE(ABORT,'injected'); END")
        r=self.client.put(f'/api/faq-management/{row["id"]}',json=self.payload(2,row=row))
        self.assertEqual(r.status_code,500);self.assertEqual(self.service.get(row['id']),row)

    def test_no_save_when_just_reading_candidate_or_form(self):
        self.client.get('/api/faq-management');self.client.get('/api/faq-management/sources/1')
        self.assertEqual(self.service.list(),[])

    def test_approval_transaction_failure_keeps_pending_and_retryable_preview(self):
        row=self.save();p=self.preview(row)
        with closing(connect(self.db)) as c,c:
            c.execute("CREATE TRIGGER fail_approval BEFORE UPDATE ON faqs WHEN NEW.review_status='reviewed' BEGIN SELECT RAISE(ABORT,'injected'); END")
        response=self.client.post(f'/api/faq-management/previews/{p["preview_id"]}/confirm')
        self.assertEqual(response.status_code,500);self.assertEqual(response.json()['detail']['code'],'save_failed')
        self.assertEqual(self.service.get(row['id']),row);self.assert_hidden(row['id'])
        with closing(connect(self.db)) as c,c:c.execute('DROP TRIGGER fail_approval')
        self.assertEqual(self.client.post(f'/api/faq-management/previews/{p["preview_id"]}/confirm').status_code,200)

    def test_same_content_edit_and_reapproval_still_changes_faq_version(self):
        row=self.enable(self.save())
        with patch('faq_management.now',return_value=row['reviewed_at']):
            edited=self.save(self.payload(row=row,question=row['question'],answer=row['answer']),row=row)
            approved=self.enable(edited)
        self.assertEqual(approved['answer'],row['answer']);self.assertEqual(approved['reviewed_at'],row['reviewed_at'])
        self.assertNotEqual(approved['version'],row['version'])

    def test_legacy_web_faq_still_available_and_file_unbound_not_available(self):
        with closing(connect(self.db)) as c,c:
            for fid,did in [(1,1),(2,2)]:
                d=get_document(self.db,did)
                c.execute("INSERT INTO faqs VALUES(?,?,'旧答案','reviewed','2026-10-01T00:00:00+00:00')",(fid,f'旧问题{fid}'))
                c.execute('INSERT INTO faq_sources VALUES(?,?,?,?)',(fid,did,d['content_fingerprint'],d['body'].split('\n\n')[0]))
        self.assertEqual(self.client.get('/api/faqs/1').status_code,200);self.assert_hidden(2)


if __name__=='__main__':unittest.main()
