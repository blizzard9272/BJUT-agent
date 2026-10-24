"""M5.7 state/preview/evidence races, on disposable SQLite and real originals only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from document_status import DocumentStatusService, init_status_schema, status_catalog
from file_documents import read_original
from file_import import FileImportService
from file_update import FileUpdateService
from ingestion import DocumentInput, import_documents
from llm_client import ModelReply
from main import create_app
from qa import ask
from retrieval import build_index, search, validate_evidence, IndexUnavailable, load_snapshot, prepare_embeddings
from storage import connect, get_document
from test_embedding import FakeEmbedding
from web_import import ImportProblem
from web_update import UpdateService
from test_web_update import html, URL

PDF = (Path(__file__).parent/'fixtures/pdf/中文分页核验-20240101.pdf').read_bytes()
TEXT = '紫藤档案核验：办理地点为东楼，需携带白色登记册。'.encode()


class DocumentStatusTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'data')
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name)/'test.sqlite3'
        import_documents([DocumentInput(title='紫藤档案核验',body=TEXT.decode(),url=URL,published_at=None),
            DocumentInput(title='其他资料',body='梧桐独立核验：校园资料另有规定。',url=URL.replace('update','other'),published_at=None)],self.db)
        self.files = FileImportService(self.db)
        for name,raw in [('说明.txt',TEXT),('说明.md',b'\xef\xbb\xbf'+TEXT+b'\r\n'),('说明.pdf',PDF)]:
            self.files.confirm(self.files.preview(name,raw)['preview_id'])
        with closing(connect(self.db)) as c,c:
            for did in range(1,6):
                c.execute("INSERT INTO faqs VALUES(?,?,'原答案','reviewed','2026-10-01T00:00:00+00:00')",(did,f'模拟问题{did}'))
                row=get_document(self.db,did)
                c.execute('INSERT INTO faq_sources VALUES(?,?,?,?)',(did,did,row['content_fingerprint'],row['body'].split('\n\n')[0]))
        build_index(self.db)
        self.service = DocumentStatusService(self.db)
        init_status_schema(self.db)

    def business(self):
        with closing(connect(self.db)) as c:
            return {t:[dict(r) for r in c.execute(f'SELECT * FROM {t} ORDER BY 1')]
                for t in ('documents','chunks','faqs','faq_sources','retrieval_state','web_update_state','file_update_state','document_status_state')}

    def change(self,did,enabled,service=None):
        service=service or self.service
        return service.confirm(service.preview(did,enabled)['preview_id'])

    def query(self,did):
        return '海棠目录核验' if did==5 else '紫藤档案核验'

    def rejected(self,call,code='stale_preview'):
        with self.assertRaises(ImportProblem) as e:call()
        self.assertEqual(e.exception.code,code)

    def test_cancel_disable_and_restore_all_formats_changes_no_business_fields(self):
        for did in (1,3,4,5):
            with self.subTest(did=did):
                before=self.business();p=self.service.preview(did,False)
                self.assertEqual([f['id'] for f in p['affected_faqs']],[did]);self.assertEqual(before,self.business())
                self.service.cancel(p['preview_id']);self.rejected(lambda:self.service.confirm(p['preview_id']),'preview_expired')
                self.assertEqual(before,self.business());self.change(did,False)
                before=self.business();p=self.service.preview(did,True);self.service.cancel(p['preview_id'])
                self.assertEqual(before,self.business());self.change(did,True)

    def test_disable_restore_preserves_content_originals_and_content_timestamps(self):
        for did in (1,3,4,5):
            old=get_document(self.db,did)
            raw=read_original(old,self.db) if did!=1 else None
            disabled=self.change(did,False);self.assertFalse(disabled['enabled']);self.assertEqual(disabled['bm25_status'],'ready')
            self.assertFalse(any(h['document_id']==did for h in search(self.query(did),self.db)['hits']))
            with TestClient(create_app(self.db)) as c:
                if raw:
                    self.assertEqual(c.get(f'/api/documents/{did}/original').status_code,409)
                    self.assertIn(c.get(f'/api/documents/{did}/pages/3').status_code,(404,409))
                self.assertEqual(c.get(f'/api/documents/{did}').json()['body'],old['body'])
            restored=self.change(did,True);self.assertTrue(restored['enabled'])
            self.assertEqual(get_document(self.db,did),old)
            self.assertTrue(any(h['document_id']==did for h in search(self.query(did),self.db)['hits']))
            if raw:self.assertEqual(read_original(get_document(self.db,did),self.db),raw)
            with closing(connect(self.db)) as c:
                self.assertIsNone(c.execute('SELECT updated_at FROM web_update_state WHERE document_id=?',(did,)).fetchone()[0])
                self.assertIsNone(c.execute('SELECT updated_at FROM file_update_state WHERE document_id=?',(did,)).fetchone()[0])
                self.assertEqual(c.execute('SELECT revision FROM document_status_state WHERE document_id=?',(did,)).fetchone()[0],2)

    def test_only_related_faq_pending_and_unrelated_content_faq_stay_usable(self):
        before=self.business();self.change(1,False);self.change(1,True);after=self.business()
        self.assertEqual(before['documents'],after['documents']);self.assertEqual(before['faq_sources'],after['faq_sources'])
        self.assertEqual(after['faqs'][0]['review_status'],'pending');self.assertIsNone(after['faqs'][0]['reviewed_at'])
        self.assertEqual(before['faqs'][1:],after['faqs'][1:])
        with TestClient(create_app(self.db)) as c:
            self.assertEqual(c.get('/api/faqs/1').status_code,409);self.assertEqual(c.get('/api/faqs/2').status_code,200)
        self.assertTrue(any(h['document_id']==2 for h in search('梧桐独立核验',self.db)['hits']))

    def test_receipt_replay_restart_does_not_switch_rebuild_or_approve(self):
        p=self.service.preview(3,False);r=self.service.confirm(p['preview_id']);before=self.business()
        other=DocumentStatusService(self.db,index_builder=Mock(side_effect=AssertionError('must not rebuild')))
        self.assertEqual(other.confirm(p['preview_id']),r);self.assertEqual(before,self.business())
        self.assertEqual(other.info(3)['last_result'],r)

    def test_unconfirmed_preview_persists_new_service_and_expires_safely(self):
        p=self.service.preview(3,False)
        other=DocumentStatusService(self.db)
        self.assertEqual(other.info(3)['pending_preview'],p)
        before=self.business()
        with closing(connect(self.db)) as c,c:c.execute("UPDATE document_status_previews SET expires_at='2000' WHERE preview_id=?",(p['preview_id'],))
        self.rejected(lambda:other.confirm(p['preview_id']),'preview_expired');self.assertEqual(before,self.business())

    def test_restore_rejects_missing_corrupt_original_and_tampered_body_all_formats(self):
        for did in (3,4,5):
            self.change(did,False);row=get_document(self.db,did);path=self.db.parent/'uploads'/row['file_path'];raw=path.read_bytes()
            path.unlink();before=self.business();self.rejected(lambda:self.service.preview(did,True),'invalid_source');self.assertEqual(before,self.business())
            path.write_bytes(raw);p=self.service.preview(did,True);path.write_bytes(b'corrupt')
            self.rejected(lambda:self.service.confirm(p['preview_id']),'invalid_source');self.assertEqual(before,self.business());path.write_bytes(raw)
            with closing(connect(self.db)) as c,c:c.execute("UPDATE documents SET body=body||'篡改' WHERE id=?",(did,))
            self.rejected(lambda:self.service.preview(did,True),'invalid_source')

    def test_restore_rejects_web_fingerprint_mismatch_without_mutation(self):
        self.change(1,False)
        with closing(connect(self.db)) as c,c:c.execute("UPDATE documents SET body=body||'篡改' WHERE id=1")
        before=self.business();self.rejected(lambda:self.service.preview(1,True),'invalid_source');self.assertEqual(before,self.business())

    def test_invalid_original_can_be_disabled_to_remove_bad_source(self):
        row=get_document(self.db,3);(self.db.parent/'uploads'/row['file_path']).unlink()
        r=self.change(3,False);self.assertEqual(r['bm25_status'],'ready');load_snapshot(self.db)

    def test_old_website_preview_and_receipt_stay_invalid_after_disable_restore(self):
        fetcher=Mock();fetcher.read.return_value=(URL,html('西楼'))
        updater=UpdateService(self.db,fetcher=fetcher)
        p=updater.check(1)['preview'];self.change(1,False);self.change(1,True)
        self.rejected(lambda:updater.confirm(p['preview_id']));self.assertIsNone(updater.info(1)['pending_preview'])
        p=updater.check(1)['preview'];updater.confirm(p['preview_id'])
        self.change(1,False);self.change(1,True);self.rejected(lambda:updater.confirm(p['preview_id']))

    def test_old_file_preview_and_receipt_stay_invalid_after_disable_restore(self):
        updater=FileUpdateService(self.db)
        p=updater.preview(3,'新版.md',TEXT+b'\n\nnew')['preview'];self.change(3,False);self.change(3,True)
        self.rejected(lambda:updater.confirm(p['preview_id']));self.assertIsNone(updater.info(3)['pending_preview'])
        p=updater.preview(3,'新版.md',TEXT+b'\n\nnew')['preview'];updater.confirm(p['preview_id'])
        self.change(3,False);self.change(3,True);self.rejected(lambda:updater.confirm(p['preview_id']))

    def test_old_status_preview_and_receipt_cannot_override_new_state(self):
        p=self.service.preview(3,False);other=self.service.preview(3,False)
        self.service.confirm(p['preview_id']);self.change(3,True)
        before=self.business()
        self.rejected(lambda:self.service.confirm(p['preview_id']));self.rejected(lambda:self.service.confirm(other['preview_id']))
        self.assertEqual(before,self.business());self.assertIsNone(self.service.info(3)['pending_preview'])

    def test_content_update_invalidates_status_preview_and_old_reindex(self):
        p=self.service.preview(3,False);updater=FileUpdateService(self.db)
        updater.confirm(updater.preview(3,'新版.txt',TEXT+b' new')['preview']['preview_id'])
        self.rejected(lambda:self.service.confirm(p['preview_id']))
        self.change(3,False);self.change(3,True)
        updater.confirm(updater.preview(3,'新版.txt',TEXT+b' newer')['preview']['preview_id'])
        self.rejected(lambda:self.service.reindex(3),'no_update');self.assertIsNone(self.service.info(3)['last_result'])

    def test_faq_impact_conflict_rejects_without_switch(self):
        p=self.service.preview(3,False)
        with closing(connect(self.db)) as c,c:c.execute("UPDATE faqs SET question='变更影响' WHERE id=3")
        before=self.business();self.rejected(lambda:self.service.confirm(p['preview_id']));self.assertEqual(before,self.business())

    def test_atomic_rollback_and_same_confirmation_retry(self):
        p=self.service.preview(3,False);before=self.business()
        with closing(connect(self.db)) as c,c:c.execute("CREATE TRIGGER reject_pause BEFORE UPDATE ON faqs BEGIN SELECT RAISE(ABORT,'test rollback'); END")
        self.rejected(lambda:self.service.confirm(p['preview_id']),'save_failed');self.assertEqual(before,self.business())
        with closing(connect(self.db)) as c,c:c.execute('DROP TRIGGER reject_pause')
        self.assertFalse(self.service.confirm(p['preview_id'])['enabled'])

    def test_concurrent_confirm_different_instances_switches_once(self):
        p=self.service.preview(3,False)
        services=[DocumentStatusService(self.db),DocumentStatusService(self.db)]
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda s:s.confirm(p['preview_id']),services))
        self.assertTrue(all(not r['enabled'] for r in results))
        self.assertEqual(self.service.info(3)['revision'],1)

    def test_competing_status_previews_only_one_can_win(self):
        previews=[self.service.preview(3,False),self.service.preview(3,False)]
        def call(p):
            try:return DocumentStatusService(self.db).confirm(p['preview_id'])['status']
            except ImportProblem as e:return e.code
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(call,previews))
        self.assertEqual(sorted(results),['disabled','stale_preview']);self.assertEqual(self.service.info(3)['revision'],1)

    def test_late_index_completion_cannot_report_or_override_newer_restored_state(self):
        entered,release=Event(),Event()
        def delayed(path):
            entered.set()
            if not release.wait(8):raise AssertionError('test did not release builder')
            return build_index(path)
        service=DocumentStatusService(self.db,index_builder=delayed)
        p=service.preview(3,False)
        with ThreadPoolExecutor(1) as pool:
            pending=pool.submit(service.confirm,p['preview_id'])
            try:
                self.assertTrue(entered.wait(5))
                self.change(3,True)  # Another process/instance has its own lock.
            finally:release.set()
            self.rejected(lambda:pending.result(timeout=10))
        self.assertTrue(get_document(self.db,3)['enabled'])
        self.assertEqual(self.service.info(3)['revision'],2)
        self.assertEqual(self.service.info(3)['last_result']['status'],'restored')

    def test_bm25_failure_pause_restart_recovery_does_not_repeat_state(self):
        for enabled in (False,True):
            broken=DocumentStatusService(self.db,index_builder=Mock(side_effect=OSError('injected')))
            p=broken.preview(3,enabled);r=broken.confirm(p['preview_id']);self.assertEqual(r['bm25_status'],'failed')
            self.assertEqual(get_document(self.db,3)['enabled'],int(enabled))
            with self.assertRaises(IndexUnavailable):search('紫藤档案核验',self.db)
            before=self.business();rev=broken.info(3)['revision']
            self.assertEqual(DocumentStatusService(self.db).confirm(p['preview_id']),r)
            r=DocumentStatusService(self.db).reindex(3);self.assertEqual(r['bm25_status'],'ready')
            self.assertEqual(self.service.info(3)['revision'],rev)
            self.assertEqual(before['documents'],self.business()['documents']);self.assertEqual(before['faqs'],self.business()['faqs'])

    def test_semantic_failure_degrades_and_retry_keeps_valid_bm25(self):
        def degraded(path):
            build_index(path)
            return {'embedding':{'status':'degraded'}}
        service=DocumentStatusService(self.db,index_builder=degraded)
        r=self.change(3,False,service);self.assertEqual(r['bm25_status'],'ready');self.assertEqual(r['semantic_status'],'degraded')
        before=self.business();index=Mock(side_effect=AssertionError('must keep valid BM25'))
        service=DocumentStatusService(self.db,index_builder=index,embedding_builder=lambda p:{'status':'ready'})
        self.assertEqual(service.reindex(3)['semantic_status'],'ready');index.assert_not_called();self.assertEqual(before,self.business())

    def test_pending_recovery_visible_after_cancel_another_preview(self):
        service=DocumentStatusService(self.db,index_builder=Mock(side_effect=OSError('injected')))
        self.change(3,False,service);self.assertEqual(service.info(3)['last_result']['bm25_status'],'failed')
        p=service.preview(3,True);service.cancel(p['preview_id'])
        self.assertEqual(service.info(3)['last_result']['bm25_status'],'failed')
        self.assertEqual(self.service.reindex(3)['bm25_status'],'ready');self.assertFalse(get_document(self.db,3)['enabled'])

    def test_old_evidence_never_revives_even_with_identical_chunk_ids_after_restore(self):
        old=search('紫藤档案核验',self.db);self.assertTrue(old['hits'])
        # Force identical IDs on rebuild, exposing the fingerprint-only ABA failure.
        with closing(connect(self.db)) as c,c:c.execute('DELETE FROM chunks')
        build_index(self.db);old=search('紫藤档案核验',self.db)
        self.change(1,False);self.change(1,True)
        with self.assertRaises(IndexUnavailable):validate_evidence(old,self.db)
        current=search('紫藤档案核验',self.db);validate_evidence(current,self.db)
        self.assertTrue(any(h['document_id']==1 and h['status_revision']==2 for h in current['hits']))

    def test_generation_during_disable_or_disable_restore_returns_no_old_sources(self):
        for restore in (False,True):
            if not get_document(self.db,1)['enabled']:self.change(1,True)
            def generate(messages):
                self.change(1,False)
                if restore:self.change(1,True)
                return ModelReply(json.dumps({'paragraphs':[{'text':'模拟回答','source_ids':[1]}],'unknowns':[]}),{},'fake')
            result=ask('紫藤档案核验',self.db,Mock(generate=generate))
            self.assertEqual(result['error_code'],'sources_changed');self.assertEqual(result['sources'],[])
            self.assertEqual(result['retrieval']['hits'],[])

    def test_disable_before_generation_validation_prevents_model_call(self):
        evidence=search('紫藤档案核验',self.db);self.change(1,False);model=Mock()
        with patch('qa.search',return_value=evidence):r=ask('紫藤档案核验',self.db,model)
        model.generate.assert_not_called();self.assertEqual(r['error_code'],'sources_changed')

    def test_schema_api_conflicts_input_validation_catalog_no_private_paths(self):
        with TestClient(create_app(self.db)) as c:
            for value in ('false',0,None):
                self.assertEqual(c.post('/api/document-states/3/preview',json={'enabled':value}).status_code,422)
            self.assertEqual(c.post('/api/document-states/3/preview',json={'enabled':True}).status_code,409)
            p=c.post('/api/document-states/3/preview',json={'enabled':False}).json()
            self.assertNotIn('file_path',json.dumps(p));self.assertNotIn('file_path',c.get('/api/document-status').text)
            self.assertEqual(c.post(f"/api/document-states/previews/{p['preview_id']}/confirm").json()['status'],'disabled')
            self.assertEqual(c.get('/api/document-states/3').json()['revision'],1)
            self.assertEqual(c.post('/api/document-states/999/preview',json={'enabled':False}).status_code,404)


if __name__ == '__main__':unittest.main()
