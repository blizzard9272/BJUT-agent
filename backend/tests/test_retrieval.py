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

from ingestion.ingestion import DocumentInput, import_documents
from api.application import create_app
from retrieval.search import IndexUnavailable, build_index, init_search_schema, search
from persistence.storage import connect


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

    def test_unrelated_import_keeps_cited_chunk_ids_and_changed_body_is_rejected(self):
        from retrieval.search import validate_evidence
        build_index(self.db)
        evidence=search('非全日制报考条件',self.db)
        self.assertTrue(evidence['hits'])
        with closing(connect(self.db)) as c:
            original={r['id']:tuple(r[k] for k in ('document_id','body','locator','document_fingerprint')) for r in c.execute('SELECT * FROM chunks')}
        extra=DocumentInput(title='合成新增条目',body='合成校园工作坊在二号楼办理。',url='https://www.bjut.edu.cn/synthetic-chunk-stability')
        import_documents([extra],self.db);build_index(self.db)
        validate_evidence(evidence,self.db)
        with closing(connect(self.db)) as c:
            current={r['id']:tuple(r[k] for k in ('document_id','body','locator','document_fingerprint')) for r in c.execute('SELECT * FROM chunks')}
        self.assertTrue(all(current.get(i)==v for i,v in original.items()))
        did=evidence['hits'][0]['document_id']
        changed=self.documents[did-1].model_copy(update={'body':self.documents[did-1].body+' 原文已换版。'})
        self.execute('UPDATE documents SET body=?,content_fingerprint=? WHERE id=?',(changed.body,changed.fingerprint(),did))
        build_index(self.db)
        with self.assertRaises(IndexUnavailable):validate_evidence(evidence,self.db)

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

    def test_numbers_years_and_phone_numbers_are_searchable(self):
        from retrieval.search import tokens
        self.assertIn('1960', tokens('1960年建校'))
        self.assertIn('67391819', tokens('咨询电话010-67391819'))
        self.assertIn('1960', tokens('１９６０年建校'))
        self.assertIn('0.10', tokens('滞还费0.10元/天'))
        # One-digit counts stay out on purpose: they cost rank without adding meaning.
        self.assertNotIn('1', tokens('每人限报1个项目'))
        doc = DocumentInput(title='合成数字检索条目',
                            body='合成咨询电话为010-88886666，合成项目自2019年起实施。',
                            url='https://www.bjut.edu.cn/synthetic-numeric-search')
        import_documents([doc], self.db)
        build_index(self.db)
        phone = search('88886666 是哪个电话', self.db)
        self.assertTrue(any('88886666' in h['excerpt'] for h in phone['hits']))
        year = search('2019 年起实施的项目', self.db)
        self.assertTrue(any('2019' in h['excerpt'] for h in year['hits']))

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
        failed = subprocess.run([sys.executable,'-m','retrieval.search','rebuild','--db',str(self.db)],cwd=self.db.parent,capture_output=True,text=True,encoding='utf-8',env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        self.assertEqual(failed.returncode,2)
        self.assertIn('索引重建失败',json.loads(failed.stdout)['error'])
        with self.assertRaises(IndexUnavailable):
            search('网上报名时间', self.db)
        self.execute('DROP TRIGGER fail_chunks')
        build_index(self.db)
        self.assertEqual(search('网上报名时间', self.db)['status'], 'ok')

    def test_index_failure_does_not_block_independent_reviewed_faqs(self):
        build_index(self.db)
        self.execute("UPDATE retrieval_state SET status='failed'")
        with TestClient(create_app(self.db)) as client:
            self.assertEqual(client.post('/api/search',json={'query':'报名时间'}).status_code,503)
            self.assertEqual(client.get('/api/faqs').status_code,410)
            self.assertEqual(client.get('/api/faqs/1').status_code,410)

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
