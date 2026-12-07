"""Storage/API regression checks use a temporary real SQLite file."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from ingestion.ingestion import DocumentInput, import_documents
from api.application import create_app
from persistence.storage import DocumentConflict, get_document, init_db, list_documents


class DocumentsTest(unittest.TestCase):
    def setUp(self):
        data = Path(__file__).resolve().parents[1] / "data"
        data.mkdir(exist_ok=True)
        self.temp = TemporaryDirectory(dir=data)
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "test.sqlite3"
        self.document = DocumentInput(
            title="测试资料（非学校事实）", body="第一段。\n\n第二段。",
            url="https://yanzhao.bjut.edu.cn/test.htm", published_at=None,
        )

    def test_empty_database_initialization_is_repeatable(self):
        init_db(self.db)
        init_db(self.db)
        self.assertEqual(list_documents(self.db), [])

    def test_duplicate_url_skips_without_changing_any_fields(self):
        first = import_documents([self.document], self.db)
        before = get_document(self.db, first[0]["id"])
        again = import_documents([self.document], self.db)
        self.assertEqual(again[0]["status"], "skipped")
        self.assertEqual(get_document(self.db, first[0]["id"]), before)
        self.assertEqual(len(list_documents(self.db)), 1)

    def test_changed_duplicate_is_explicit_conflict_and_batch_rolls_back(self):
        import_documents([self.document], self.db)
        before = get_document(self.db, 1)
        new = self.document.model_copy(update={"url": "https://yanzhao.bjut.edu.cn/other.htm"})
        changed = self.document.model_copy(update={"body": "模拟变更，不得覆盖"})
        with self.assertRaises(DocumentConflict):
            import_documents([new, changed], self.db)
        self.assertEqual(get_document(self.db, 1), before)
        self.assertEqual(len(list_documents(self.db)), 1)

    def test_changed_metadata_also_conflicts(self):
        import_documents([self.document], self.db)
        for field, value in [("title", "新标题"), ("published_at", "2026-10-08")]:
            with self.subTest(field=field), self.assertRaises(DocumentConflict):
                import_documents([DocumentInput.model_validate({**self.document.model_dump(), field: value})], self.db)

    def test_missing_date_is_null_and_data_survives_new_app(self):
        import_documents([self.document], self.db)
        for _ in range(2):
            with TestClient(create_app(self.db)) as client:
                response = client.get("/api/documents/1")
                self.assertEqual(response.status_code, 200)
                self.assertIsNone(response.json()["published_at"])
                self.assertEqual(response.json()["body"], self.document.body)
                self.assertEqual(len(response.json()["content_fingerprint"]), 64)

    def test_list_detail_missing_and_health_contract(self):
        with TestClient(create_app(self.db)) as client:
            self.assertEqual(client.get("/api/documents").json(), [])
            import_documents([self.document], self.db)
            result = client.get("/api/documents").json()
            self.assertEqual(result[0]["title"], self.document.title)
            self.assertNotIn("body", result[0])
            self.assertEqual(client.get("/api/documents/999999").status_code, 404)
            self.assertEqual(client.get("/api/documents/0").status_code, 404)
            self.assertEqual(client.get("/api/health").json(), {"status": "ok"})

    def test_concurrent_import_keeps_one_row(self):
        init_db(self.db)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: import_documents([self.document], self.db), range(2)))
        self.assertEqual(sorted(r[0]["status"] for r in outcomes), ["inserted", "skipped"])
        self.assertEqual(len(list_documents(self.db)), 1)

    def test_invalid_input_rejected_before_database_write(self):
        for update in [{"body": "  "}, {"url": "javascript:alert(1)"}, {"published_at": "not-a-date"}]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                DocumentInput.model_validate({**self.document.model_dump(), **update})
        self.assertFalse(self.db.exists())

    def test_seed_has_two_real_documents_and_can_import_offline(self):
        path = Path(__file__).resolve().parents[1] / "seed" / "official_documents.json"
        inputs = [DocumentInput.model_validate(row) for row in json.loads(path.read_text(encoding="utf-8"))]
        self.assertEqual(len(inputs), 2)
        import_documents(inputs, self.db)
        self.assertEqual(len(list_documents(self.db)), 2)
        for row in inputs:
            self.assertGreater(len(row.body), 1000)


if __name__ == "__main__":
    unittest.main()
