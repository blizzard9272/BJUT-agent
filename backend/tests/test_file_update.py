"""Explicit replacement; all files, faults and database writes are isolated."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from file_import import FileImportService
from file_update import FileUpdateService
from file_documents import read_original
from main import create_app
from retrieval import search, validate_evidence, IndexUnavailable, build_index, prepare_embeddings, load_snapshot
from test_embedding import FakeEmbedding
from vector_cache import chunk_key
from storage import init_db, connect, get_document, list_documents
from web_import import ImportProblem

PDF = (Path(__file__).parent/'fixtures/pdf/中文分页核验-20240101.pdf').read_bytes()
OLD = '玉兰档案核验旧版：办理地址为东楼，需携带白色登记册。'.encode()
NEW = '玉兰档案核验新版：办理地址为西楼，需携带蓝色登记册。'.encode()


class FileUpdateTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'data')
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name)/'test.sqlite3'
        init_db(self.db)
        self.files = FileImportService(self.db)
        for name, raw in [('旧说明.txt', OLD), ('无关.md', OLD)]:
            self.files.confirm(self.files.preview(name, raw)['preview_id'])
        with closing(connect(self.db)) as c,c:
            for did in [1,2]:
                c.execute("INSERT INTO faqs VALUES(?,?,'旧答案','reviewed','2026-10-01')",(did,f'问答{did}'))
                c.execute('INSERT INTO faq_sources VALUES(?,?,?,?)',(did,did,get_document(self.db,did)['content_fingerprint'],'核验'))
        self.service = FileUpdateService(self.db)
        self.before = self.business()

    def business(self):
        with closing(connect(self.db)) as c:
            return {t:[dict(r) for r in c.execute(f'SELECT * FROM {t} ORDER BY 1')]
                    for t in ['documents','chunks','faqs','faq_sources','retrieval_state']}

    def preview(self, name='新说明.md', raw=NEW, title='新说明'):
        return self.service.preview(1,name,raw,title)['preview']

    def test_preview_cancel_expiry_keep_everything(self):
        p=self.preview();self.assertEqual(self.before,self.business())
        self.assertEqual(len(list((self.db.parent/'uploads').iterdir())),2)
        self.assertEqual([f['id'] for f in p['affected_faqs']],[1])
        self.service.cancel(p['preview_id'])
        with self.assertRaises(ImportProblem):self.service.confirm(p['preview_id'])
        p=self.preview()
        with closing(connect(self.db)) as c,c:c.execute("UPDATE file_update_previews SET expires_at='2000' WHERE preview_id=?",(p['preview_id'],))
        with self.assertRaises(ImportProblem) as e:self.service.confirm(p['preview_id'])
        self.assertEqual(e.exception.code,'preview_expired');self.assertEqual(self.before,self.business())

    def test_exact_bytes_id_first_collection_faq_and_old_original_retained(self):
        old=get_document(self.db,1);p=self.preview();r=self.service.confirm(p['preview_id'])
        new=get_document(self.db,1)
        self.assertEqual(r['bm25_status'],'ready');self.assertEqual(r['affected_faq_ids'],[1])
        self.assertEqual(new['id'],1);self.assertEqual(new['collected_at'],old['collected_at'])
        self.assertEqual(new['body'],p['after']['body']);self.assertEqual(read_original(new,self.db),NEW)
        self.assertNotEqual(new['file_path'],old['file_path']);self.assertEqual(read_original(old,self.db),OLD)
        business=self.business();self.assertEqual(business['documents'][1],self.before['documents'][1])
        self.assertEqual(business['faqs'][0]['review_status'],'pending');self.assertIsNone(business['faqs'][0]['reviewed_at'])
        self.assertEqual(business['faqs'][1],self.before['faqs'][1]);self.assertEqual(business['faq_sources'],self.before['faq_sources'])
        self.assertTrue(self.service.info(1)['updated_at'])

    def test_all_format_pairs_clear_or_replace_page_snapshots_and_download(self):
        for old_name, old_raw in [('old.txt',OLD),('old.md',OLD),('old.pdf',PDF)]:
            for name,raw in [('new.txt',NEW),('new.md',NEW),('new.pdf',PDF)]:
                with self.subTest(old=old_name,new=name):
                    did=self.files.confirm(self.files.preview(old_name,old_raw)['preview_id'])['document_id']
                    old=get_document(self.db,did)
                    p=self.service.preview(did,name,raw,'版本替换')['preview'];self.service.confirm(p['preview_id'])
                    new=get_document(self.db,did);self.assertEqual(read_original(new,self.db),raw)
                    self.assertEqual(new['collected_at'],old['collected_at'])
                    with TestClient(create_app(self.db)) as client:
                        self.assertEqual(client.get(f'/api/documents/{did}/original').content,raw)
                        detail=client.get(f'/api/documents/{did}').json()
                        if name.endswith('.pdf'):
                            self.assertEqual([v['page_number'] for v in detail['pages']],[1,2,3,4])
                            self.assertEqual(client.get(f'/api/documents/{did}/pages/3').status_code,200)
                        else:
                            self.assertIsNone(detail['pages']);self.assertIsNone(new['pages_json'])
                            self.assertEqual(client.get(f'/api/documents/{did}/pages/3').status_code,404)

    def test_same_original_and_metadata_no_update_but_metadata_change_updates(self):
        r=self.service.preview(1,'旧说明.txt',OLD,'旧说明')
        self.assertEqual(r['status'],'unchanged');self.assertIsNone(r['preview'])
        self.assertEqual(self.before,self.business());self.assertIsNone(self.service.info(1)['updated_at'])
        p=self.preview('旧说明.txt',OLD,'新标题');self.service.confirm(p['preview_id'])
        self.assertEqual(get_document(self.db,1)['title'],'新标题')

    def test_normal_same_name_upload_is_independent(self):
        r=self.files.confirm(self.files.preview('旧说明.txt',NEW)['preview_id'])
        self.assertEqual(r['document_id'],3);self.assertEqual(get_document(self.db,1),self.before['documents'][0])

    def test_duplicate_confirm_concurrent_and_restart_does_not_save_or_index(self):
        p=self.preview();key=p['preview_id']
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(lambda _:self.service.confirm(key),range(2)))
        before=self.business();stamp=self.service.info(1)['updated_at']
        with patch('file_update.write_original',side_effect=AssertionError('must not write')):
            restarted=FileUpdateService(self.db)
            with patch.object(restarted,'reindex',side_effect=AssertionError('must not rebuild')):
                self.assertEqual(restarted.confirm(key),results[0])
        self.assertEqual(results[0],results[1]);self.assertEqual(before,self.business())
        self.assertEqual(stamp,restarted.info(1)['updated_at'])

    def test_unconfirmed_restart_preserves_exact_preview_bytes(self):
        p=self.preview();restarted=FileUpdateService(self.db)
        self.assertEqual(restarted.info(1)['pending_preview'],p)
        restarted.confirm(p['preview_id']);self.assertEqual(read_original(get_document(self.db,1),self.db),NEW)

    def test_stale_preview_receipt_and_revision_aba_refuse(self):
        a=self.preview();b=self.preview(raw=NEW+b'\n\nOther text')
        self.service.confirm(a['preview_id'])
        with self.assertRaises(ImportProblem) as e:self.service.confirm(b['preview_id'])
        self.assertEqual(e.exception.code,'stale_preview')
        c=self.preview(raw=OLD);self.service.confirm(c['preview_id'])
        with self.assertRaises(ImportProblem):self.service.confirm(a['preview_id'])

    def test_tampered_old_source_original_and_faq_impact_refuse(self):
        p=self.preview()
        with closing(connect(self.db)) as c,c:c.execute("UPDATE faqs SET question='新问句' WHERE id=1")
        with self.assertRaises(ImportProblem) as e:self.service.confirm(p['preview_id'])
        self.assertEqual(e.exception.code,'stale_preview')
        p=self.preview();old=get_document(self.db,1)
        (self.db.parent/'uploads'/old['file_path']).write_bytes(b'tampered')
        with self.assertRaises(ImportProblem):self.service.confirm(p['preview_id'])
        self.assertEqual(get_document(self.db,1),old)

    def test_disk_failure_and_db_rollback_clean_only_new_original(self):
        p=self.preview();key=p['preview_id']
        with patch('file_update.write_original',side_effect=OSError('injected')):
            with self.assertRaises(ImportProblem) as e:self.service.confirm(key)
            self.assertEqual(e.exception.code,'save_failed')
        self.assertEqual(self.before,self.business())
        with closing(connect(self.db)) as c,c:c.execute("CREATE TRIGGER reject_pending BEFORE UPDATE ON faqs BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(ImportProblem):self.service.confirm(key)
        self.assertEqual(self.before,self.business());self.assertEqual(len(list((self.db.parent/'uploads').iterdir())),2)
        with closing(connect(self.db)) as c,c:c.execute('DROP TRIGGER reject_pending')
        self.service.confirm(key);self.assertEqual(read_original(get_document(self.db,1),self.db),NEW)

    def test_old_evidence_and_vectors_invalidated_before_failed_index_recovery(self):
        hits=search('玉兰档案核验',self.db);p=self.preview()
        with patch.object(self.service,'index_builder',side_effect=RuntimeError('injected')):
            r=self.service.confirm(p['preview_id'])
        self.assertEqual(r['status'],'updated_index_failed')
        with self.assertRaises(IndexUnavailable):search('玉兰档案核验',self.db)
        with self.assertRaises(IndexUnavailable):validate_evidence(hits,self.db)
        before=get_document(self.db,1);stamp=self.service.info(1)['updated_at']
        self.service.reindex(1);self.assertEqual(get_document(self.db,1),before)
        self.assertEqual(self.service.info(1)['updated_at'],stamp)
        self.assertTrue(any('西楼' in h['excerpt'] for h in search('玉兰档案核验',self.db)['hits']))
        with self.assertRaises(IndexUnavailable):validate_evidence(hits,self.db)

    def test_http_preview_confirm_info_and_guarded_scope(self):
        with TestClient(create_app(self.db)) as c:
            r=c.post('/api/file-updates/documents/1/preview?filename=new.txt&title=新版',content=NEW,headers={'content-type':'application/octet-stream'})
            self.assertEqual(r.status_code,200,r.text);p=r.json()['preview']
            self.assertNotIn('file_path',json.dumps(p))
            self.assertEqual(c.post(f"/api/file-updates/previews/{p['preview_id']}/confirm").status_code,200)
            self.assertEqual(c.get('/api/file-updates/documents/1').json()['last_result']['document_id'],1)
            self.assertEqual(c.get('/api/faqs/1').status_code,409)
            self.assertEqual(c.post('/api/file-updates/documents/999/preview?filename=a.txt',content=NEW).status_code,404)
            self.assertEqual(c.post('/api/file-updates/documents/1/preview?filename=../bad.txt',content=NEW).status_code,400)
            self.assertEqual(c.post('/api/file-updates/documents/1/preview?filename=a.txt&path=x',content=NEW).status_code,400)

    def test_semantic_failure_invalidates_old_vectors_and_recovers_without_bm25_rebuild(self):
        fake=FakeEmbedding();build_index(self.db,embedding_client=fake)
        _,_,rows,_=load_snapshot(self.db);keys=[chunk_key(r) for r in rows if r['document_id']==1]
        service=FileUpdateService(self.db,index_builder=lambda db:build_index(db,embedding_client=fake),
                                  embedding_builder=lambda db:prepare_embeddings(db,fake))
        p=service.preview(1,'new.md',NEW,'新说明')['preview'];fake.failure='embedding_timeout'
        result=service.confirm(p['preview_id']);self.assertEqual(result['status'],'updated_semantic_degraded')
        with closing(connect(self.db)) as c:
            self.assertTrue(all(not c.execute("SELECT 1 FROM embedding_cache WHERE kind='document' AND cache_key=?",(key,)).fetchone() for key in keys))
        r=search('玉兰档案核验',self.db,embedding_client=fake)
        self.assertEqual(r['retrieval_mode'],'bm25');self.assertTrue(r['hits'])
        state=load_snapshot(self.db)[0];stamp=service.info(1)['updated_at'];fake.failure=None;fake.calls=[]
        self.assertEqual(service.reindex(1)['semantic_status'],'ready')
        self.assertEqual(load_snapshot(self.db)[0],state);self.assertEqual(service.info(1)['updated_at'],stamp)
        self.assertEqual(sum(len(texts) for kind,texts in fake.calls if kind=='document'),1)
        self.assertEqual(search('玉兰档案核验',self.db,embedding_client=fake)['retrieval_mode'],'hybrid')
        calls=len(fake.calls);service.reindex(1);service.confirm(p['preview_id']);self.assertEqual(calls,len(fake.calls))
        self.assertEqual(self.business()['faqs'][0]['review_status'],'pending')

    def test_unchanged_and_cancel_keep_persistent_index_recovery(self):
        key=self.preview()['preview_id']
        with patch.object(self.service,'index_builder',side_effect=OSError('injected')):self.service.confirm(key)
        old=get_document(self.db,1)
        self.assertEqual(self.service.preview(1,old['file_name'],NEW,old['title'])['status'],'unchanged')
        self.assertEqual(self.service.info(1)['last_result']['bm25_status'],'failed')
        p=self.preview(raw=OLD);self.service.cancel(p['preview_id'])
        self.assertEqual(self.service.info(1)['last_result']['bm25_status'],'failed')

    def test_crash_after_commit_restarts_with_pending_receipt_and_exact_original(self):
        key=self.preview()['preview_id']
        with patch.object(self.service,'reindex',side_effect=RuntimeError('process exit')):
            with self.assertRaises(RuntimeError):self.service.confirm(key)
        row=get_document(self.db,1);stamp=self.service.info(1)['updated_at']
        service=FileUpdateService(self.db);self.assertEqual(service.confirm(key)['bm25_status'],'pending')
        self.assertEqual(read_original(row,self.db),NEW)
        self.assertEqual(service.reindex(1)['bm25_status'],'ready')
        self.assertEqual(row,get_document(self.db,1));self.assertEqual(stamp,service.info(1)['updated_at'])

    def test_partial_write_and_generated_name_collision_never_delete_old(self):
        p=self.preview();old=get_document(self.db,1)
        with patch('file_import.os.fsync',side_effect=OSError('disk failure')):
            with self.assertRaises(ImportProblem):self.service.confirm(p['preview_id'])
        self.assertEqual(len(list((self.db.parent/'uploads').iterdir())),2)
        with closing(connect(self.db)) as c:
            after=json.loads(c.execute('SELECT after_json FROM file_update_previews WHERE preview_id=?',(p['preview_id'],)).fetchone()[0])
        path=self.db.parent/'uploads'/after['file_path'];path.write_bytes(b'collision sentinel')
        with self.assertRaises(ImportProblem):self.service.confirm(p['preview_id'])
        self.assertEqual(path.read_bytes(),b'collision sentinel');self.assertEqual(read_original(old,self.db),OLD)
        self.assertEqual(self.before,self.business())

    def test_competing_service_previews_cannot_stale_overwrite(self):
        other=FileUpdateService(self.db);one=self.preview()['preview_id']
        two=other.preview(1,'another.txt',OLD+b'\n\nAnother version','第二版')['preview']['preview_id']
        def confirm(pair):
            s,k=pair
            try:return s.confirm(k)['document_id']
            except ImportProblem as e:return e.code
        with ThreadPoolExecutor(max_workers=2) as pool:r=list(pool.map(confirm,[(self.service,one),(other,two)]))
        self.assertEqual(r.count(1),1);self.assertIn('stale_preview',r);self.assertEqual(self.service.info(1)['revision'],1)

    def test_stored_preview_byte_tampering_rejected(self):
        p=self.preview()
        with closing(connect(self.db)) as c,c:c.execute('UPDATE file_update_previews SET raw=? WHERE preview_id=?',(OLD,p['preview_id']))
        with self.assertRaises(ImportProblem):self.service.confirm(p['preview_id'])
        self.assertEqual(self.before,self.business());self.assertEqual(len(list((self.db.parent/'uploads').iterdir())),2)

    def test_limits_unsupported_formats_and_page_count_inherit_parser(self):
        for name,raw in [('bad.pdf',b'%PDF-bad'),('a.txt',b'x'*(1024*1024+1)),('bad.docx',OLD),
                         ('a.md',b'\xff'),('scanned.pdf',(Path(__file__).parent/'fixtures/pdf/scanned-image.pdf').read_bytes())]:
            with self.subTest(name=name),self.assertRaises(ImportProblem):self.service.preview(1,name,raw)
        self.assertEqual(self.before,self.business())

    def test_disabled_and_web_documents_refuse_file_replacement(self):
        with closing(connect(self.db)) as c,c:c.execute('UPDATE documents SET enabled=0 WHERE id=1')
        with self.assertRaises(ImportProblem) as e:self.preview()
        self.assertEqual(e.exception.code,'unsupported_update')

    def test_revision_change_refuses_even_when_old_fingerprint_is_restored(self):
        p=self.preview();self.service.init_schema(self.db)
        with closing(connect(self.db)) as c,c:c.execute('INSERT INTO file_update_state VALUES(1,NULL,1)')
        with self.assertRaises(ImportProblem) as e:self.service.confirm(p['preview_id'])
        self.assertEqual(e.exception.code,'stale_preview');self.assertEqual(self.before,self.business())

    def test_preview_bound_and_confirmed_raw_released(self):
        for n in range(20):self.preview(title=f'预览{n}')
        with self.assertRaises(ImportProblem) as e:self.preview()
        self.assertEqual(e.exception.code,'preview_limit')
        with closing(connect(self.db)) as c:key=c.execute('SELECT preview_id FROM file_update_previews ORDER BY rowid LIMIT 1').fetchone()[0]
        self.service.confirm(key)
        with closing(connect(self.db)) as c:self.assertIsNone(c.execute('SELECT raw FROM file_update_previews WHERE preview_id=?',(key,)).fetchone()[0])


if __name__=='__main__':unittest.main()
