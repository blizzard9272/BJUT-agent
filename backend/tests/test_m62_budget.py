"""Offline tests for M6.2 durable authorization, request caps, and settlement."""
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from persistence import m62_budget
from integrations.embedding_client import EmbeddingClient, EmbeddingSettings, EmbeddingError
from integrations.llm_client import BailianClient, ModelError, Settings as AnswerSettings


class M62BudgetTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger = Path(self.temp.name) / "ledger.sqlite3"
        self.run_id = "test-m62-budget"
        m62_budget.initialize_budget_ledger(self.ledger, self.run_id)
        self.evidence = {
            "id": 1, "title": "Authorized public source", "published_at": "2026-10-18",
            "source_kind": "web", "file_name": None, "page_number": None,
            "admission_year": 2027, "locator": "正文第1段", "excerpt": "authorized excerpt", "context": "",
        }
        self.env = patch.dict(os.environ, {
            "BJUT_M62_REAL_MODE": "true",
            "BJUT_M62_PROVIDER_AUTHORIZED": "true",
            "BJUT_M62_BUDGET_DB": str(self.ledger),
            "BJUT_M62_RUN_ID": self.run_id,
            "BJUT_PROVIDER_CALLS_ALLOWED": "true",
            "BJUT_M62_ALLOWED_QUERY_JSON": json.dumps(["small input", "local fixture input", "must not escape cap"]),
            "BJUT_M62_ALLOWED_ANSWER_JSON": json.dumps(["local fixture question"]),
            "BJUT_M62_ALLOWED_DOCUMENT_SHA256_JSON": json.dumps([
                hashlib.sha256("allowed chunk".encode("utf-8")).hexdigest()]),
            "BJUT_M62_ALLOWED_EVIDENCE_SHA256_JSON": json.dumps([m62_budget.evidence_fingerprint(self.evidence)]),
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_unauthorized_reservation_is_rejected_without_ledger_entry(self):
        with patch.dict(os.environ, {"BJUT_M62_PROVIDER_AUTHORIZED": "false"}):
            with self.assertRaises(m62_budget.M62BudgetError) as error:
                m62_budget.reserve_embedding(["public excerpt"], "document", "text-embedding-v4", "cn-beijing")
        self.assertEqual(error.exception.code, "m62_authorization_required")
        self.assertEqual(m62_budget.ledger_snapshot(self.ledger, self.run_id)["requests"], [])

    def test_real_copy_without_batch_approval_returns_real_authorization_error(self):
        with patch.dict(os.environ, {"BJUT_M62_REAL_MODE": "true", "BJUT_M62_PROVIDER_AUTHORIZED": "false",
                                     "BJUT_PROVIDER_CALLS_ALLOWED": "false"}):
            with self.assertRaises(EmbeddingError) as embedding_error:
                EmbeddingClient(EmbeddingSettings(api_key="fixture-only", enabled=True, dimensions=64),
                                httpx.MockTransport(lambda request: self.fail("network called"))).embed(
                                    ["local fixture input"], text_type="query")
            with self.assertRaises(ModelError) as answer_error:
                BailianClient(AnswerSettings(api_key="fixture-only"),
                              httpx.MockTransport(lambda request: self.fail("network called"))).generate(
                                  [{"role": "user", "content": "anything"}])
        self.assertEqual(embedding_error.exception.code, "m62_authorization_required")
        self.assertEqual(answer_error.exception.code, "m62_authorization_required")
        self.assertIn("M6.2真实调用尚未授权", str(answer_error.exception))
        self.assertEqual(m62_budget.ledger_snapshot(self.ledger, self.run_id)["requests"], [])

    def test_query_and_document_payload_scope_are_exact(self):
        with self.assertRaises(m62_budget.M62BudgetError) as query_error:
            m62_budget.reserve_embedding(["unapproved user question"], "query", "text-embedding-v4", "cn-beijing")
        self.assertEqual(query_error.exception.code, "m62_scope_violation")
        with self.assertRaises(m62_budget.M62BudgetError) as document_error:
            m62_budget.reserve_embedding(["not in the frozen corpus"], "document", "text-embedding-v4", "cn-beijing")
        self.assertEqual(document_error.exception.code, "m62_scope_violation")
        self.assertEqual(m62_budget.ledger_snapshot(self.ledger, self.run_id)["requests"], [])

    def test_embedding_cap_persists_across_reopen_and_denies_request_41(self):
        for _ in range(m62_budget.POLICY["max_embedding_requests"]):
            request_id = m62_budget.reserve_embedding(["small input"], "query", "text-embedding-v4", "cn-beijing")
            m62_budget.settle_request(request_id, input_tokens=2)
        m62_budget.initialize_budget_ledger(self.ledger, self.run_id)
        with self.assertRaises(m62_budget.M62BudgetError) as error:
            m62_budget.reserve_embedding(["must not escape cap"], "query", "text-embedding-v4", "cn-beijing")
        self.assertEqual(error.exception.code, "m62_budget_exhausted")
        snapshot = m62_budget.ledger_snapshot(self.ledger, self.run_id)
        self.assertEqual(snapshot["by_provider"]["embedding"]["requests"], 40)

    def test_cost_ceiling_blocks_request_before_insert(self):
        with patch.dict(m62_budget.POLICY, {"max_cost_yuan": "0.000010"}):
            limited_ledger = Path(self.temp.name) / "limited-ledger.sqlite3"
            m62_budget.initialize_budget_ledger(limited_ledger, self.run_id)
            with patch.dict(os.environ, {"BJUT_M62_BUDGET_DB": str(limited_ledger)}):
                first = m62_budget._reserve(m62_budget._active(), "embedding", "query", "text-embedding-v4",
                                            "cn-beijing", 1, Decimal("0.000009"))
                with self.assertRaises(m62_budget.M62BudgetError) as error:
                    m62_budget._reserve(m62_budget._active(), "embedding", "query", "text-embedding-v4",
                                        "cn-beijing", 1, Decimal("0.000002"))
                self.assertEqual(len(m62_budget.ledger_snapshot(limited_ledger, self.run_id)["requests"]), 1)
        self.assertEqual(error.exception.code, "m62_budget_exhausted")
        self.assertTrue(first)

    def test_mocked_embedding_success_is_settled_and_counted_without_network(self):
        settings = EmbeddingSettings(api_key="fixture-only", enabled=True, dimensions=64)
        response = {"output": {"embeddings": [{"text_index": 0, "embedding": [1.0] + [0.0] * 63}]},
                    "usage": {"total_tokens": 7}}
        client = EmbeddingClient(settings, httpx.MockTransport(lambda request: httpx.Response(200, json=response)))
        reply = client.embed(["local fixture input"], text_type="query")
        self.assertEqual(reply.usage["total_tokens"], 7)
        snapshot = m62_budget.ledger_snapshot(self.ledger, self.run_id)
        request = snapshot["requests"][0]
        self.assertEqual(request["status"], "settled")
        self.assertEqual(request["input_tokens"], 7)
        self.assertEqual(snapshot["by_provider"]["embedding"]["requests"], 1)

    def test_mocked_answer_success_is_settled_and_counted_without_network(self):
        settings = AnswerSettings(api_key="fixture-only", model="deepseek-v4.1-flash")
        response = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 19, "completion_tokens": 5, "total_tokens": 24}}
        client = BailianClient(settings, httpx.MockTransport(lambda request: httpx.Response(200, json=response)))
        prompt = json.dumps({"question": "local fixture question", "evidence": [self.evidence]}, ensure_ascii=False)
        reply = client.generate([{"role": "user", "content": prompt}])
        self.assertEqual(reply.model, "deepseek-v4.1-flash")
        snapshot = m62_budget.ledger_snapshot(self.ledger, self.run_id)
        request = snapshot["requests"][0]
        self.assertEqual(request["status"], "settled")
        self.assertEqual(request["input_tokens"], 19)
        self.assertEqual(request["output_tokens"], 5)
        self.assertEqual(snapshot["by_provider"]["answer"]["requests"], 1)

    def test_answer_payload_scope_must_match_question_and_exact_evidence(self):
        with self.assertRaises(m62_budget.M62BudgetError) as question_error:
            m62_budget.reserve_answer([{"role": "user", "content": json.dumps({
                "question": "unapproved question", "evidence": [self.evidence]})}],
                "deepseek-v4.1-flash", "cn-beijing", 1500)
        self.assertEqual(question_error.exception.code, "m62_scope_violation")
        altered = {**self.evidence, "excerpt": "different public text"}
        with self.assertRaises(m62_budget.M62BudgetError) as evidence_error:
            m62_budget.reserve_answer([{"role": "user", "content": json.dumps({
                "question": "local fixture question", "evidence": [altered]})}],
                "deepseek-v4.1-flash", "cn-beijing", 1500)
        self.assertEqual(evidence_error.exception.code, "m62_scope_violation")
        self.assertEqual(m62_budget.ledger_snapshot(self.ledger, self.run_id)["requests"], [])

    def test_provider_timeout_is_uncertain_and_cannot_be_silently_retried(self):
        settings = EmbeddingSettings(api_key="fixture-only", enabled=True, dimensions=64)
        def timeout(_request):
            raise httpx.ReadTimeout("fixture timeout")
        client = EmbeddingClient(settings, httpx.MockTransport(timeout))
        with self.assertRaises(EmbeddingError) as error:
            client.embed(["local fixture input"], text_type="query")
        self.assertEqual(error.exception.code, "embedding_timeout")
        snapshot = m62_budget.ledger_snapshot(self.ledger, self.run_id)
        self.assertEqual(snapshot["requests"][0]["status"], "uncertain")
        self.assertEqual(snapshot["by_provider"]["embedding"]["uncertain"], 1)


if __name__ == "__main__":
    unittest.main()
