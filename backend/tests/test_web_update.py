"""Single-document update state machine. All mutations and HTML changes are isolated."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch, Mock

from fastapi.testclient import TestClient
import httpx

from ingestion import import_documents
from main import create_app
from retrieval import build_index, search, validate_evidence, IndexUnavailable
from storage import connect, get_document
from web_import import ArticleFetcher, extract_article, ImportProblem, ImportService
from web_update import UpdateService
from test_embedding import FakeEmbedding
from vector_cache import chunk_key
from retrieval import prepare_embeddings, load_snapshot

URL = 'https://www.bjut.edu.cn/info/1001/update.htm'
TEXT = '玉兰档案核验办理说明：申请学生应根据通知提交材料，核对课程与对象条件。'
def html(place='东楼', title='玉兰档案核验通知', date='2026-10-01'):
    return (f'<meta name="ArticleTitle" content="{title}"><meta name="PubDate" content="{date}">'
            f'<article><p>{TEXT}核验地址为{place}。</p><p>{TEXT}请携带本人有效证件。</p></article>').encode()

class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'data')
        self.addCleanup(self.temp.cleanup)
        self.db=Path(self.temp.name)/'update.sqlite3'
        self.old=extract_article(html(),URL)[0]
        import_documents([self.old],self.db)
        import_documents([self.old.model_copy(update={'url':URL.replace('update','other'),'title':'无关资料'})],self.db)
        with closing(connect(self.db)) as c,c:
            for fid,did in [(1,1),(2,2)]:
                c.execute("INSERT INTO faqs VALUES(?,?,'旧标准答案','reviewed','2026-10-01T00:00:00+00:00')",(fid,f'核验问题{fid}'))
                doc=get_document(self.db,did)
                c.execute('INSERT INTO faq_sources VALUES(?,?,?,?)',(fid,did,doc['content_fingerprint'],TEXT))
        build_index(self.db)
        self.fetcher=Mock();self.fetcher.read.return_value=(URL,html('西楼'))
        self.service=UpdateService(self.db,fetcher=self.fetcher)
        self.before=self.business()

    def business(self):
        with closing(connect(self.db)) as c:
            return {t:[dict(r) for r in c.execute(f'SELECT * FROM {t} ORDER BY 1')] for t in ['documents','chunks','faqs','faq_sources','retrieval_state']}

    def preview(self,service=None):return (service or self.service).check(1)['preview']['preview_id']

    def test_unchanged_records_only_check_not_success_or_index(self):
        self.fetcher.read.return_value=(URL,html())
        with patch('web_update.build_index') as build,patch('embedding_client.EmbeddingClient.embed') as embed:
            self.assertEqual(self.service.check(1)['status'],'unchanged')
            build.assert_not_called();embed.assert_not_called()
        self.assertEqual(self.before,self.business())
        self.assertEqual(self.service.info(1)['last_check_status'],'unchanged')
        self.assertIsNone(self.service.info(1)['updated_at'])

    def test_real_extractor_rejection_keeps_business_and_success_time(self):
        self.fetcher.read.return_value=(URL,b'<html><h1>login or unsupported page</h1></html>')
        with self.assertRaises(ImportProblem):self.service.check(1)
        self.assertEqual(self.before,self.business())
        self.assertEqual(self.service.info(1)['last_check_status'],'failed')
        self.assertIsNone(self.service.info(1)['updated_at'])

    def test_fetch_failure_and_rate_limit_keep_content(self):
        for code,status in [('read_timeout',504),('rate_limited',429),('read_failed',502)]:
            self.fetcher.read.side_effect=ImportProblem(code,'固定失败',status)
            with self.assertRaises(ImportProblem):self.service.check(1)
            self.assertEqual(self.before,self.business())

    def test_cancel_and_expired_preview_never_update(self):
        key=self.preview();self.service.cancel(key)
        with self.assertRaises(ImportProblem):self.service.confirm(key)
        key=self.preview()
        with closing(connect(self.db)) as c,c:c.execute("UPDATE web_update_previews SET expires_at='2000-01-01T00:00:00+00:00' WHERE preview_id=?",(key,))
        with self.assertRaises(ImportProblem):self.service.confirm(key)
        self.assertEqual(self.before,self.business())

    def test_exact_preview_confirm_and_faq_atomic_pending(self):
        preview=self.service.check(1)['preview'];key=preview['preview_id']
        self.assertEqual(preview['before']['body'],self.old.body)
        self.assertIn('西楼',preview['after']['body'])
        self.assertEqual([f['id'] for f in preview['affected_faqs']],[1])
        self.assertEqual(self.before,self.business())
        self.fetcher.read.side_effect=AssertionError('confirm must not fetch')
        result=self.service.confirm(key)
        self.assertEqual(result['bm25_status'],'ready')
        doc=get_document(self.db,1)
        self.assertEqual(doc['body'],preview['after']['body'])
        self.assertEqual(doc['content_fingerprint'],preview['after']['content_fingerprint'])
        self.assertEqual(doc['collected_at'],self.before['documents'][0]['collected_at'])
        now=self.business()
        self.assertEqual(now['documents'][1],self.before['documents'][1])
        self.assertEqual(now['faqs'][0]['review_status'],'pending')
        self.assertIsNone(now['faqs'][0]['reviewed_at'])
        self.assertEqual(now['faqs'][1],self.before['faqs'][1])
        self.assertEqual(now['faq_sources'],self.before['faq_sources'])
        self.assertTrue(self.service.info(1)['updated_at'])

    def test_transaction_rolls_back_body_and_receipt_when_faq_write_fails(self):
        key=self.preview()
        with closing(connect(self.db)) as c,c:
            c.execute("CREATE TRIGGER reject_pending BEFORE UPDATE ON faqs BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):self.service.confirm(key)
        self.assertEqual(self.before,self.business())
        with closing(connect(self.db)) as c:self.assertIsNone(c.execute('SELECT confirmed_at FROM web_update_previews WHERE preview_id=?',(key,)).fetchone()[0])

    def test_two_previews_old_one_conflicts(self):
        first=self.preview()
        self.fetcher.read.return_value=(URL,html('南楼'))
        second=self.preview()
        self.service.confirm(first)
        with self.assertRaises(ImportProblem) as error:self.service.confirm(second)
        self.assertEqual(error.exception.code,'stale_preview')
        self.assertIn('西楼',get_document(self.db,1)['body'])

    def test_same_confirmation_is_idempotent_concurrent_and_after_restart(self):
        key=self.preview()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.service.confirm(key),range(2)))
        after=self.business()
        restarted=UpdateService(self.db,fetcher=self.fetcher)
        with patch.object(restarted,'reindex',side_effect=AssertionError('duplicate must not reindex')):
            result=restarted.confirm(key)
        self.assertEqual(after,self.business());self.assertEqual(result['document_id'],1)
        self.assertEqual(self.fetcher.read.call_count,1)
        self.assertEqual(results[0],results[1])

    def test_unconfirmed_preview_survives_restart(self):
        key=self.preview();service=UpdateService(self.db,fetcher=self.fetcher)
        self.assertEqual(service.info(1)['pending_preview']['preview_id'],key)
        service.confirm(key)
        self.assertIn('西楼',get_document(self.db,1)['body'])

    def test_no_change_after_update_preserves_success_time_and_faq_pending(self):
        self.service.confirm(self.preview());updated=self.service.info(1)['updated_at'];before=self.business()
        with patch.object(self.service,'reindex',side_effect=AssertionError()):
            self.assertEqual(self.service.check(1)['status'],'unchanged')
        self.assertEqual(before,self.business());self.assertEqual(updated,self.service.info(1)['updated_at'])

    def test_changed_title_or_date_is_not_treated_as_unchanged(self):
        for raw in [html(title='玉兰核验修订通知'),html(date='2026-10-02')]:
            self.fetcher.read.return_value=(URL,raw)
            self.assertEqual(self.service.check(1)['status'],'changed')
        self.assertEqual(self.before,self.business())

    def test_url_redirect_and_collision_refuse_without_merge(self):
        for target in [URL.replace('update','moved'),URL.replace('update','other')]:
            self.fetcher.read.return_value=(target,html('西楼'))
            with self.assertRaises(ImportProblem) as error:self.service.check(1)
            self.assertEqual(error.exception.code,'url_changed')
        self.assertEqual(self.before,self.business())

    def test_confirm_checks_actual_old_body_not_just_stored_hash(self):
        key=self.preview()
        with closing(connect(self.db)) as c,c:c.execute("UPDATE documents SET body=body||'另一个修改' WHERE id=1")
        with self.assertRaises(ImportProblem) as error:self.service.confirm(key)
        self.assertEqual(error.exception.code,'stale_preview')

    def test_old_reference_invalid_and_new_evidence_matches_new_body(self):
        old=search('玉兰档案核验',self.db)
        self.service.confirm(self.preview())
        with self.assertRaises(IndexUnavailable):validate_evidence(old,self.db)
        new=search('玉兰档案核验',self.db)
        hits=[h for h in new['hits'] if h['document_id']==1]
        self.assertTrue(hits);self.assertTrue(any('西楼' in h['excerpt'] for h in hits))
        self.assertTrue(all('东楼' not in h['excerpt'] for h in hits))

    def test_bm25_failure_pauses_search_and_retry_does_not_rewrite(self):
        service=UpdateService(self.db,fetcher=self.fetcher,index_builder=Mock(side_effect=OSError('injected')))
        result=service.confirm(self.preview(service));self.assertEqual(result['bm25_status'],'failed')
        with self.assertRaises(IndexUnavailable):search('玉兰档案核验',self.db)
        doc=get_document(self.db,1);updated=service.info(1)['updated_at']
        service.index_builder=build_index
        self.assertEqual(service.reindex(1)['bm25_status'],'ready')
        self.assertEqual(get_document(self.db,1),doc);self.assertEqual(service.info(1)['updated_at'],updated)
        self.assertEqual(self.fetcher.read.call_count,1)

    def test_crash_after_commit_repeat_confirm_does_not_resave(self):
        key=self.preview()
        with patch.object(self.service,'reindex',side_effect=RuntimeError('simulated process exit')):
            with self.assertRaises(RuntimeError):self.service.confirm(key)
        doc=get_document(self.db,1)
        service=UpdateService(self.db,fetcher=self.fetcher)
        self.assertEqual(service.confirm(key)['bm25_status'],'pending')
        self.assertEqual(service.reindex(1)['bm25_status'],'ready')
        self.assertEqual(doc,get_document(self.db,1))

    def test_api_pause_faq_and_reject_file_update(self):
        with TestClient(create_app(self.db,update_service=self.service)) as client:
            self.assertEqual(len(client.get('/api/faqs').json()),2)
            check=client.post('/api/document-updates/documents/1/check');self.assertEqual(check.status_code,200)
            key=check.json()['preview']['preview_id']
            self.assertEqual(client.post(f'/api/document-updates/previews/{key}/confirm').status_code,200)
            self.assertEqual(client.get('/api/faqs/1').status_code,409)
            self.assertEqual([f['id'] for f in client.get('/api/faqs').json()],[2])
            self.assertEqual(client.get('/api/faqs/2').status_code,200)
            self.assertEqual(client.get('/api/document-updates/documents/1').status_code,200)
            self.assertEqual(client.post('/api/document-updates/documents/999/check').status_code,404)

    def test_shared_fetcher_safety_rate_limit_and_extraction_used(self):
        requests=[]
        def send(request):
            requests.append(request)
            return httpx.Response(200,headers={'content-type':'text/html'},stream=httpx.ByteStream(html('西楼')))
        fetcher=ArticleFetcher(resolver=lambda _:['8.8.8.8'],transport=httpx.MockTransport(send))
        importer=ImportService(self.db,fetcher=fetcher)
        service=UpdateService(self.db,fetcher=importer.fetcher,lock=importer.lock)
        self.assertEqual(service.check(1)['status'],'changed')
        with self.assertRaises(ImportProblem) as e:service.check(1)
        self.assertEqual(e.exception.status,429);self.assertEqual(len(requests),1)
        self.assertEqual(requests[0].headers['host'],'www.bjut.edu.cn')
        self.assertEqual(requests[0].extensions['sni_hostname'],'www.bjut.edu.cn')

    def test_changed_faq_impact_requires_new_preview(self):
        key=self.preview()
        with closing(connect(self.db)) as c,c:c.execute("UPDATE faqs SET question='新问题' WHERE id=1")
        with self.assertRaises(ImportProblem) as e:self.service.confirm(key)
        self.assertEqual(e.exception.code,'stale_preview')
        self.assertEqual(get_document(self.db,1)['body'],self.old.body)

    def test_semantic_failure_degrades_bm25_and_retry_reuses_other_vectors(self):
        fake=FakeEmbedding();build_index(self.db,embedding_client=fake)
        _,_,oldrows,_=load_snapshot(self.db)
        oldkeys=[chunk_key(r) for r in oldrows if r['document_id']==1]
        service=UpdateService(self.db,fetcher=self.fetcher,
            index_builder=lambda db:build_index(db,embedding_client=fake),
            embedding_builder=lambda db:prepare_embeddings(db,fake))
        key=self.preview(service);fake.failure='embedding_timeout'
        result=service.confirm(key)
        self.assertEqual(result['status'],'updated_semantic_degraded')
        with closing(connect(self.db)) as c:
            self.assertTrue(all(not c.execute("SELECT 1 FROM embedding_cache WHERE kind='document' AND cache_key=?",(k,)).fetchone() for k in oldkeys))
        r=search('玉兰档案核验',self.db,embedding_client=fake)
        self.assertEqual(r['retrieval_mode'],'bm25');self.assertTrue(r['hits'])
        state=load_snapshot(self.db)[0];fake.failure=None;fake.calls=[]
        fixed=service.reindex(1)
        self.assertEqual(fixed['semantic_status'],'ready')
        self.assertEqual(load_snapshot(self.db)[0],state)
        self.assertEqual(sum(len(texts) for kind,texts in fake.calls if kind=='document'),len([r for r in oldrows if r['document_id']==1]))
        self.assertEqual(search('玉兰档案核验',self.db,embedding_client=fake)['retrieval_mode'],'hybrid')
        count=len(fake.calls);service.reindex(1);service.confirm(key)
        self.assertEqual(count,len(fake.calls))

    def test_unexpected_semantic_error_never_marks_valid_bm25_failed(self):
        self.service.confirm(self.preview())
        self.service.embedding_builder=Mock(side_effect=RuntimeError('injected'))
        self.assertEqual(self.service.reindex(1)['status'],'updated_semantic_degraded')
        self.assertTrue(search('玉兰档案核验',self.db)['hits'])

    def test_outdated_receipt_never_resurrects_previous_version(self):
        first=self.preview();self.service.confirm(first)
        self.fetcher.read.return_value=(URL,html('南楼'))
        self.service.confirm(self.preview())
        with self.assertRaises(ImportProblem):self.service.confirm(first)
        self.assertIn('南楼',get_document(self.db,1)['body'])

    def test_independent_services_compete_without_stale_overwrite(self):
        one=self.preview()
        other=UpdateService(self.db,fetcher=Mock())
        other.fetcher.read.return_value=(URL,html('南楼'));two=self.preview(other)
        def confirm(pair):
            service,key=pair
            try:return service.confirm(key)['document_id']
            except ImportProblem as error:return error.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(confirm,[(self.service,one),(other,two)]))
        self.assertEqual(outcomes.count(1),1);self.assertIn('stale_preview',outcomes)
        self.assertEqual(self.service.info(1)['revision'],1)

    def test_failure_after_success_keeps_success_stamp_and_no_more_embeddings(self):
        self.service.confirm(self.preview());updated=self.service.info(1)['updated_at'];before=self.business()
        self.fetcher.read.return_value=(URL,b'<html>unsupported</html>')
        with patch('embedding_client.EmbeddingClient.embed') as embed:
            with self.assertRaises(ImportProblem):self.service.check(1)
            embed.assert_not_called()
        self.assertEqual(before,self.business());self.assertEqual(updated,self.service.info(1)['updated_at'])

    def test_invalid_extracted_metadata_records_sanitized_failure(self):
        self.fetcher.read.return_value=(URL,html().replace('玉兰档案核验通知'.encode(),b'  '))
        with self.assertRaises(ImportProblem):self.service.check(1)
        self.assertEqual(self.service.info(1)['last_check_status'],'failed')
        self.assertEqual(self.before,self.business())

if __name__=='__main__':unittest.main()
