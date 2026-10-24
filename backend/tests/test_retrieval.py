"""M3 uses real source snapshots in temporary SQLite databases."""
from contextlib import closing
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys
import unittest

from fastapi.testclient import TestClient

from ingestion import DocumentInput, import_documents
from main import create_app
from retrieval import IndexUnavailable, build_index, init_search_schema, search
from storage import connect
from faqs import FAQInput, prepare_faqs


class RetrievalTest(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        (root / 'data').mkdir(exist_ok=True)
        self.temp = TemporaryDirectory(dir=root / 'data')
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / 'test.sqlite3'
        self.documents = [DocumentInput.model_validate(d) for d in json.loads((root / 'seed/official_documents.json').read_text(encoding='utf-8'))]
        import_documents(self.documents, self.db)
        init_search_schema(self.db)

    def execute(self, sql, params=()):
        with closing(connect(self.db)) as c, c:
            c.execute(sql, params)

    def test_unprepared_is_explicit_and_build_is_repeatable(self):
        with self.assertRaises(IndexUnavailable):
            search('非全日制报考条件', self.db)
        first = build_index(self.db)
        second = build_index(self.db)
        self.assertEqual(first['chunks'], second['chunks'])
        self.assertGreater(first['chunks'], 100)
        with closing(connect(self.db)) as c:
            for row in c.execute('SELECT document_id,body,locator FROM chunks'):
                self.assertIn(row['body'], self.documents[row['document_id']-1].body)
                self.assertRegex(row['locator'], r'正文第\d+段')
                self.assertFalse(row['body'].startswith('[原文图片'))

    def test_relevant_question_year_and_object_constraints(self):
        build_index(self.db)
        result = search('2027年非全日制报考条件', self.db)
        self.assertEqual(result['status'], 'ok')
        self.assertTrue(any('在职定向就业' in h['excerpt'] for h in result['hits']))
        self.assertTrue(all('非全日制' in h['excerpt'] or '非全日制' in h['locator'] for h in result['hits']))
        self.assertEqual(search('2026年硕士招生报考条件', self.db)['hits'], [])
        self.assertEqual(search('2028年硕士报名时间', self.db)['hits'], [])
        self.assertEqual(search('今年硕士报名时间', self.db)['hits'], [])
        calendar = search('2026年网上报名时间', self.db)
        self.assertTrue(any('2026年10月15日至24日' in h['excerpt'] for h in calendar['hits']))
        self.assertTrue(all(h['admission_year'] == 2027 and h['published_at'] == '2026-10-08' for h in calendar['hits']))
        alumni = search('2027年非应届考生1105报考点', self.db)
        self.assertTrue(any('连续缴纳6个月' in h['excerpt'] and '报考' in h['context'] for h in alumni['hits']))

    def test_unknown_topic_does_not_pad_unrelated_hits_and_limit_is_respected(self):
        build_index(self.db)
        for question in ['宿舍空调收费标准', '火星校区怎么申请', '图书馆开放时间']:
            self.assertEqual(search(question, self.db)['status'], 'no_results')
        result = search('1105报考点网上报名时间', self.db, limit=3)
        self.assertGreater(len(result['hits']), 0)
        self.assertLessEqual(len(result['hits']), 3)
        self.assertTrue(any(h['document_id'] == 2 and '报名时间' in h['excerpt'] for h in result['hits']))

    def test_disabled_sources_are_removed_without_blocking_other_sources(self):
        build_index(self.db)
        self.execute('UPDATE documents SET enabled=0 WHERE id=1')
        result = search('网上报名时间', self.db)
        self.assertTrue(result['hits'])
        self.assertTrue(all(h['document_id'] == 2 for h in result['hits']))
        self.execute('UPDATE documents SET enabled=0')
        self.assertEqual(search('网上报名时间', self.db)['hits'], [])

    def test_changed_body_blocks_stale_chunks_and_rebuild_reads_new_body(self):
        build_index(self.db)
        changed = self.documents[0].model_copy(update={'body': self.documents[0].body.replace('只接受在职定向就业人员报考', '示例变更后的报考对象')})
        self.execute('UPDATE documents SET body=?,content_fingerprint=? WHERE id=1', (changed.body, changed.fingerprint()))
        with self.assertRaises(IndexUnavailable):
            search('非全日制报考条件', self.db)
        build_index(self.db)
        self.assertFalse(any('只接受在职定向就业' in h['excerpt'] for h in search('非全日制报考条件', self.db)['hits']))

    def test_body_changed_without_fingerprint_and_corrupt_chunks_are_blocked(self):
        build_index(self.db)
        self.execute("UPDATE chunks SET body='损坏的片段' WHERE id=1")
        with self.assertRaises(IndexUnavailable):
            search('网上报名时间', self.db)
        build_index(self.db)
        self.execute("UPDATE documents SET body=body || '未更新指纹的变更' WHERE id=1")
        with self.assertRaises(IndexUnavailable):
            search('网上报名时间', self.db)

    def test_failed_rebuild_marks_unavailable_and_success_restores(self):
        build_index(self.db)
        self.execute("CREATE TRIGGER fail_chunks BEFORE INSERT ON chunks BEGIN SELECT RAISE(ABORT, 'simulated disk write failure'); END")
        backend = Path(__file__).resolve().parents[1]
        failed = subprocess.run([sys.executable,'retrieval.py','rebuild','--db',str(self.db)],cwd=backend,capture_output=True,text=True,encoding='utf-8',env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        self.assertEqual(failed.returncode,2)
        self.assertIn('索引重建失败',json.loads(failed.stdout)['error'])
        with self.assertRaises(IndexUnavailable):
            search('网上报名时间', self.db)
        self.execute('DROP TRIGGER fail_chunks')
        build_index(self.db)
        self.assertEqual(search('网上报名时间', self.db)['status'], 'ok')

    def test_index_failure_does_not_block_independent_reviewed_faqs(self):
        seed = Path(__file__).resolve().parents[1] / 'seed/official_faqs.json'
        prepare_faqs([FAQInput.model_validate(r) for r in json.loads(seed.read_text(encoding='utf-8'))],self.db)
        build_index(self.db)
        self.execute("UPDATE retrieval_state SET status='failed'")
        with TestClient(create_app(self.db)) as client:
            self.assertEqual(client.post('/api/search',json={'query':'报名时间'}).status_code,503)
            self.assertEqual(len(client.get('/api/faqs').json()),2)
            self.assertEqual(client.get('/api/faqs/1').status_code,200)

    def test_api_validation_and_restart_without_rebuild(self):
        build_index(self.db)
        responses=[]
        for _ in range(2):
            with TestClient(create_app(self.db)) as client:
                r=client.post('/api/search',json={'query':'1105报考点网上报名时间','limit':5})
                self.assertEqual(r.status_code,200)
                responses.append(r.json())
                for body in [{'query':'   '},{'query':'x','limit':6},{'query':'x'*1001}]:
                    self.assertEqual(client.post('/api/search',json=body).status_code,422)
        self.assertEqual(responses[0],responses[1])


if __name__ == '__main__':
    unittest.main()
