"""Offline API-scope middleware tests; every route uses an in-process FastAPI app."""
from pathlib import Path
import sys
import unittest

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "work" / "M6.2" / "tools"))
from serve_m62 import install_fixed_scope_middleware


class M62ScopeMiddlewareTest(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        install_fixed_scope_middleware(app, {"fixed retrieval question"}, {"fixed answer question"})

        @app.post("/api/search")
        async def search(request: Request):
            return await request.json()

        @app.post("/api/ask")
        async def answer(request: Request):
            return await request.json()

        @app.post("/api/import")
        async def import_document():
            return {"saved": True}

        self.client = TestClient(app)

    def test_exact_questions_reach_read_routes_with_body_intact(self):
        response = self.client.post("/api/search", json={"query": "fixed retrieval question"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["query"], "fixed retrieval question")
        response = self.client.post("/api/ask", json={"query": "fixed answer question"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["query"], "fixed answer question")

    def test_unapproved_queries_and_all_mutations_are_denied(self):
        for path in ("/api/search", "/api/ask", "/api/import"):
            with self.subTest(path=path):
                response = self.client.post(path, json={"query": "unapproved user text"})
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.put("/api/anything").status_code, 403)
        self.assertEqual(self.client.delete("/api/anything").status_code, 403)

    def test_api_schema_routes_are_not_opened_in_authorized_copy(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)


if __name__ == "__main__":
    unittest.main()
