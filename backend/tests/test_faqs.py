"""FAQ validity and preparation use isolated SQLite files; never the live database."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from faqs import FAQInput, prepare_faqs
from ingestion import DocumentInput, import_documents
from main import create_app
from storage import connect


class FAQTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]
        (self.root / 'data').mkdir(exist_ok=True)
        self.temp = TemporaryDirectory(dir=self.root / 'data')
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / 'test.sqlite3'
        self.seed = [FAQInput.model_validate(row) for row in json.loads((self.root / 'seed/official_faqs.json').read_text(encoding='utf-8'))]
        docs = [DocumentInput.model_validate(row) for row in json.loads((self.root / 'seed/official_documents.json').read_text(encoding='utf-8'))]
        import_documents(docs, self.db)

    def change(self, sql, params=()):
        with closing(connect(self.db)) as connection, connection:
            connection.execute(sql, params)

    def test_repeat_prepare_preserves_ids_review_time_and_documents(self):
        with closing(connect(self.db)) as c:
            before = [tuple(r) for r in c.execute('SELECT * FROM documents ORDER BY id')]
        first = prepare_faqs(self.seed, self.db)
        with TestClient(create_app(self.db)) as client:
            snapshot = client.get('/api/faqs').json()
            self.assertEqual(len(snapshot), 2)
            self.assertTrue(all(row['available'] and row['review_status'] == 'reviewed' for row in snapshot))
            self.assertEqual([r['status'] for r in prepare_faqs(self.seed, self.db)], ['skipped', 'skipped'])
            self.assertEqual(client.get('/api/faqs').json(), snapshot)
            for result in first:
                detail = client.get(f"/api/faqs/{result['id']}").json()
                self.assertTrue(detail['sources'][0]['excerpt'])
        with closing(connect(self.db)) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM documents ORDER BY id')], before)

    def test_invalid_states_hide_from_list_and_detail_never_leaks_answer(self):
        changes = [
            "UPDATE faqs SET review_status='pending' WHERE id=1",
            "UPDATE faqs SET reviewed_at=NULL WHERE id=1",
            "DELETE FROM faq_sources WHERE faq_id=1",
            "UPDATE documents SET enabled=0 WHERE id=1",
            "UPDATE documents SET content_fingerprint='changed' WHERE id=1",
            "UPDATE documents SET body=body || '未重新计算指纹的变更' WHERE id=1",
            "UPDATE faq_sources SET excerpt='正文中没有的摘录' WHERE faq_id=1",
        ]
        prepare_faqs(self.seed, self.db)
        backup = Path(self.temp.name) / 'valid.sqlite3'
        with closing(sqlite3.connect(self.db)) as c, closing(sqlite3.connect(backup)) as b:
            c.backup(b)
        for sql in changes:
            with self.subTest(sql=sql):
                with closing(sqlite3.connect(backup)) as b, closing(sqlite3.connect(self.db)) as c:
                    b.backup(c)
                self.change(sql)
                with TestClient(create_app(self.db)) as client:
                    self.assertEqual([r['id'] for r in client.get('/api/faqs').json()], [2])
                    response = client.get('/api/faqs/1')
                    self.assertEqual(response.status_code, 409)
                    self.assertEqual(response.json()['detail']['code'], 'faq_unavailable')
                    self.assertNotIn('answer', response.text)

    def test_missing_bound_document_blocks_answer(self):
        prepare_faqs(self.seed, self.db)
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('DELETE FROM documents WHERE id=1')
        with TestClient(create_app(self.db)) as client:
            self.assertEqual(client.get('/api/faqs/1').status_code, 409)

    def test_any_invalid_source_blocks_multi_source_answer(self):
        prepare_faqs(self.seed, self.db)
        with closing(connect(self.db)) as c, c:
            c.execute('INSERT INTO faq_sources SELECT 1,document_id,reviewed_fingerprint,excerpt FROM faq_sources WHERE faq_id=2')
        self.change('UPDATE documents SET enabled=0 WHERE id=2')
        with TestClient(create_app(self.db)) as client:
            self.assertEqual(client.get('/api/faqs').json(), [])
            self.assertEqual(client.get('/api/faqs/1').status_code, 409)

    def test_prepare_will_not_reapprove_pending_or_overwrite_changed_answer(self):
        prepare_faqs(self.seed, self.db)
        self.change("UPDATE faqs SET review_status='pending' WHERE id=1")
        with self.assertRaises(ValueError):
            prepare_faqs(self.seed, self.db)
        self.change("UPDATE faqs SET review_status='reviewed',answer='人工修改，不应覆盖' WHERE id=1")
        with self.assertRaises(ValueError):
            prepare_faqs(self.seed, self.db)

    def test_prepare_requires_pinned_current_fingerprint_and_exact_excerpt(self):
        self.change("UPDATE documents SET content_fingerprint='new' WHERE id=2")
        with self.assertRaises(ValueError):
            prepare_faqs(self.seed, self.db)
        with closing(connect(self.db)) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM faqs').fetchone()[0], 0)
        self.assertNotEqual(self.seed[0].sources[0].reviewed_fingerprint, '')

    def test_restart_app_and_missing_id(self):
        prepare_faqs(self.seed, self.db)
        values=[]
        for _ in range(2):
            with TestClient(create_app(self.db)) as client:
                values.append(client.get('/api/faqs').json())
                self.assertEqual(client.get('/api/faqs/999999').status_code, 404)
        self.assertEqual(values[0], values[1])


if __name__ == '__main__':
    unittest.main()
