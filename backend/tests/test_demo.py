"""M6.1: real SQLite migration/snapshots and built frontend API boundaries."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from fastapi.testclient import TestClient
from main import create_app
from llm_client import BailianClient, ModelError
from embedding_client import EmbeddingClient, EmbeddingSettings, EmbeddingError
from version import APP_VERSION

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
from demo_data import copy_bundle, tables, originals, assert_preserved, initialize_demo, reset_demo, verify_bundle


class DemoTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=ROOT / 'work/M6.1')
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.dist = self.home / 'dist'
        self.dist.mkdir()
        (self.dist / 'index.html').write_text('<html>Built Vue test shell</html>', 'utf-8')
        (self.dist / 'assets').mkdir()
        (self.dist / 'assets/app.js').write_text('/* fixture asset */', 'utf-8')

    def test_static_files_hash_root_and_api_errors_never_fall_back_to_home(self):
        app = create_app(self.home / 'empty.sqlite3', frontend_dist=self.dist)
        with TestClient(app) as c:
            self.assertIn('Built Vue test shell', c.get('/').text)
            self.assertEqual(c.head('/').status_code, 200)
            self.assertIn('javascript', c.get('/assets/app.js').headers['content-type'])
            for url in ['/api/does-not-exist', '/api', '/assets/missing.js', '/missing', '/backend/.env', '/uploads/a.txt', '/bjut.sqlite3']:
                for method in ('GET', 'HEAD', 'POST'):
                    with self.subTest(url=url, method=method):
                        r = c.request(method, url, headers={'accept':'text/html'})
                        self.assertEqual(r.status_code, 404)
                        self.assertNotIn('Built Vue test shell', r.text)
            self.assertEqual(c.get('/api/runtime').json()['version'], APP_VERSION)
            self.assertEqual(c.get('/openapi.json').json()['info']['version'], APP_VERSION)
            self.assertEqual(c.get('/docs').status_code, 200)
            self.assertEqual(c.get('/api/documents').json(), [])
            self.assertEqual(c.get('/api/faqs').json(), [])

    def test_old_formal_snapshot_migrates_preserving_every_old_row_and_original(self):
        copy_bundle(ROOT / 'backend/data/bjut.sqlite3', self.home / 'copy')
        db = self.home / 'copy/bjut.sqlite3'
        before, files = tables(db), originals(db.parent / 'uploads')
        old_faqs = before['faqs']['rows']
        for _ in range(2):
            with TestClient(create_app(db, frontend_dist=self.dist)) as c:
                result = c.get('/api/faqs').json()
                self.assertEqual(len(result), len(old_faqs))
                for row in result:
                    old = next(dict(zip(before['faqs']['columns'], r)) for r in old_faqs if r[0] == row['id'])
                    self.assertEqual(row['answer'], old['answer'])
                    self.assertTrue(row['sources'])
                for d in c.get('/api/documents').json():
                    if d['source_kind'] == 'file':
                        self.assertEqual(c.get(d['download_url']).status_code, 200)
            assert_preserved(before, tables(db))
            self.assertEqual(files, originals(db.parent / 'uploads'))

    def test_explicit_reset_archives_edits_and_reuses_verified_baseline(self):
        demo = self.home / 'demo'
        db = initialize_demo(demo, ROOT / 'backend/data/bjut.sqlite3')
        original = tables(db)
        with closing(sqlite3.connect(db)) as c, c:
            c.execute("UPDATE faqs SET answer='local demo edit' WHERE id=1")
        self.assertEqual(initialize_demo(demo, ROOT / 'backend/data/bjut.sqlite3'), db)
        self.assertNotEqual(tables(db), original)
        archive = reset_demo(demo)
        self.assertEqual(tables(db), original)
        self.assertNotEqual(tables(archive / 'bjut.sqlite3'), original)
        verify_bundle(demo / 'baseline')

    def test_reset_refuses_corrupted_backup_and_retains_current_data(self):
        demo = self.home / 'demo'
        db = initialize_demo(demo, ROOT / 'backend/data/bjut.sqlite3')
        before = tables(db)
        (demo / 'baseline/bjut.sqlite3').write_bytes(b'corrupted')
        with self.assertRaises(ValueError):
            reset_demo(demo)
        self.assertEqual(tables(db), before)

    def test_backup_refuses_missing_registered_original(self):
        copy_bundle(ROOT / 'backend/data/bjut.sqlite3', self.home / 'copy')
        upload = next((self.home / 'copy/uploads').iterdir())
        upload.unlink()
        with self.assertRaises(ValueError):
            copy_bundle(self.home / 'copy/bjut.sqlite3', self.home / 'incomplete')
        self.assertFalse((self.home / 'incomplete').exists())

    def test_provider_guard_cannot_be_bypassed_by_existing_credentials_or_transport(self):
        transport = Mock()
        with patch.dict(os.environ, {'BJUT_PROVIDER_CALLS_ALLOWED':'false'}):
            with self.assertRaises(ModelError) as error:
                BailianClient(transport=transport).generate([])
            self.assertEqual(error.exception.code, 'model_calls_disabled')
            with self.assertRaises(EmbeddingError):
                EmbeddingClient(settings=EmbeddingSettings(enabled=True, api_key='fixture'), transport=transport).embed(['test'], text_type='query')
        transport.assert_not_called()

    def test_missing_build_fails_before_exposing_partial_demo(self):
        with self.assertRaises(RuntimeError):
            create_app(self.home / 'unused.sqlite3', frontend_dist=self.home / 'absent')


if __name__ == '__main__':
    unittest.main()
