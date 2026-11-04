"""Durable cumulative guard for the 2026-10-18 open RAG demo batch."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

POLICY = {
    "max_cost_yuan": "10.00", "max_model_requests": 200,
    "max_embedding_requests": 300, "max_embedding_items": 300,
    "max_firecrawl_searches": 20, "max_firecrawl_reads": 60,
    "max_firecrawl_credits": 100,
    "model": "qwen3.7-flash-2026-07-15", "embedding_model": "text-embedding-v4",
    "dimensions": 1024, "region": "cn-beijing",
    "model_input_yuan_per_million": "0.2", "model_output_yuan_per_million": "0.8",
    "embedding_yuan_per_million": "0.5", "firecrawl_search_credits_per_5_results": 2,
    "firecrawl_basic_read_credits_per_page": 1,
}

# The user requested disabling the demo's application-side budget gates.
# Keep the immutable policy and cumulative request ledger for accounting and
# restart integrity, but do not reject calls at those historical thresholds.
LIMITS_ENFORCED = False


class BudgetError(RuntimeError):
    def __init__(self, code="rag_budget_exhausted"):
        self.code = code
        super().__init__(code)


def _db(path):
    from persistence.postgres_store import is_postgres, Connection
    if is_postgres(path):
        return Connection(path, autocommit=True)
    c = sqlite3.connect(path, timeout=20, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA synchronous=FULL")
    return c


def initialize(path, run_id):
    from persistence.postgres_store import is_postgres, assert_schema
    if is_postgres(path):
        assert_schema(path)
        return
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    policy = json.dumps(POLICY, sort_keys=True, separators=(",", ":"))
    with closing(_db(path)) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE IF NOT EXISTS rag_run (singleton INTEGER PRIMARY KEY CHECK(singleton=1), run_id TEXT NOT NULL, policy_json TEXT NOT NULL, created_at TEXT NOT NULL)")
        c.execute("""CREATE TABLE IF NOT EXISTS rag_requests (
            request_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, provider TEXT NOT NULL,
            request_type TEXT NOT NULL, status TEXT NOT NULL, reserved_cost TEXT NOT NULL,
            actual_cost TEXT, reserved_credits INTEGER NOT NULL DEFAULT 0,
            actual_credits INTEGER, units INTEGER NOT NULL DEFAULT 1,
            input_tokens INTEGER, output_tokens INTEGER, payload_bytes INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, settled_at TEXT)""")
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT run_id,policy_json FROM rag_run WHERE singleton=1").fetchone()
        if row is None:
            c.execute("INSERT INTO rag_run VALUES(1,?,?,?)", (run_id, policy, datetime.now(timezone.utc).isoformat()))
        elif row["run_id"] != run_id or row["policy_json"] != policy:
            c.execute("ROLLBACK")
            raise BudgetError("rag_budget_unavailable")
        c.execute("COMMIT")


class RagBudget:
    def __init__(self, path=None, run_id=None):
        self.path = Path(path or os.environ.get("BJUT_RAG_BUDGET_DB", "")).resolve()
        self.run_id = run_id or os.environ.get("BJUT_RAG_RUN_ID", "")
        if not str(self.path) or not self.path.is_file() or not self.run_id:
            raise BudgetError("rag_budget_unavailable")
        self._verify()

    def _verify(self):
        with closing(_db(self.path)) as c:
            row = c.execute("SELECT run_id,policy_json FROM rag_run WHERE singleton=1").fetchone()
        expected = json.dumps(POLICY, sort_keys=True, separators=(",", ":"))
        if row is None or row["run_id"] != self.run_id or row["policy_json"] != expected:
            raise BudgetError("rag_budget_unavailable")

    def reserve(self, provider, request_type, *, payload_bytes=0, units=1, max_output_tokens=1200,
                credits=0, model=""):
        from security.data_domains import require_egress
        require_egress(('embedding_document' if request_type=='document' else 'embedding_query')
                       if provider=='embedding' else provider,self.path)
        if provider not in {"model", "embedding", "firecrawl_search", "firecrawl_read"} or type(units) is not int or units < 1:
            raise BudgetError("rag_budget_unavailable")
        if provider == "model":
            cost = (Decimal(payload_bytes) * Decimal(POLICY["model_input_yuan_per_million"])
                    + Decimal(max_output_tokens) * Decimal(POLICY["model_output_yuan_per_million"])) / Decimal(1_000_000)
        elif provider == "embedding":
            cost = Decimal(payload_bytes) * Decimal(POLICY["embedding_yuan_per_million"]) / Decimal(1_000_000)
        else:
            cost = Decimal(0)
        now = datetime.now(timezone.utc).isoformat()
        request_id = uuid4().hex
        with closing(_db(self.path)) as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                run = c.execute("SELECT run_id FROM rag_run WHERE singleton=1").fetchone()
                if run is None or run["run_id"] != self.run_id:
                    raise BudgetError("rag_budget_unavailable")
                if LIMITS_ENFORCED:
                    counts = {r["provider"]: r["n"] for r in c.execute("SELECT provider,COUNT(*) n FROM rag_requests WHERE run_id=? GROUP BY provider", (self.run_id,))}
                    item_count = c.execute("SELECT COALESCE(SUM(units),0) FROM rag_requests WHERE run_id=? AND provider='embedding'", (self.run_id,)).fetchone()[0]
                    credit_count = c.execute("SELECT COALESCE(SUM(CASE WHEN status='settled' THEN COALESCE(actual_credits,reserved_credits) ELSE reserved_credits END),0) FROM rag_requests WHERE run_id=? AND provider LIKE 'firecrawl_%'", (self.run_id,)).fetchone()[0]
                    limits = {"model": POLICY["max_model_requests"], "embedding": POLICY["max_embedding_requests"],
                              "firecrawl_search": POLICY["max_firecrawl_searches"], "firecrawl_read": POLICY["max_firecrawl_reads"]}
                    if counts.get(provider, 0) >= limits[provider]:
                        raise BudgetError("rag_budget_exhausted")
                    if provider == "embedding" and item_count + units > POLICY["max_embedding_items"]:
                        raise BudgetError("rag_budget_exhausted")
                    if credit_count + credits > POLICY["max_firecrawl_credits"]:
                        raise BudgetError("rag_budget_exhausted")
                    exposure = sum((Decimal(r["actual_cost"] if r["status"] == "settled" else r["reserved_cost"])
                                    for r in c.execute("SELECT status,actual_cost,reserved_cost FROM rag_requests WHERE run_id=?", (self.run_id,))), Decimal(0))
                    if exposure + cost > Decimal(POLICY["max_cost_yuan"]):
                        raise BudgetError("rag_budget_exhausted")
                c.execute("INSERT INTO rag_requests(request_id,run_id,provider,request_type,status,reserved_cost,reserved_credits,units,payload_bytes,created_at) VALUES(?,?,?,?,'reserved',?,?,?,?,?)",
                          (request_id, self.run_id, provider, request_type, str(cost), credits, units, payload_bytes, now))
                from agent.rag_steps import bind_reservation
                bind_reservation(c, self.path, request_id)
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
        return request_id

    def settle(self, request_id, *, input_tokens=None, output_tokens=0, credits=None):
        with closing(_db(self.path)) as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT provider,reserved_cost,reserved_credits,status FROM rag_requests WHERE request_id=? AND run_id=?", (request_id, self.run_id)).fetchone()
            if row is None or row["status"] != "reserved":
                c.execute("ROLLBACK")
                raise BudgetError("rag_budget_unavailable")
            actual = Decimal(row["reserved_cost"])
            if row["provider"] == "model" and type(input_tokens) is int and input_tokens >= 0 and type(output_tokens) is int and output_tokens >= 0:
                actual = (Decimal(input_tokens) * Decimal(POLICY["model_input_yuan_per_million"])
                          + Decimal(output_tokens) * Decimal(POLICY["model_output_yuan_per_million"])) / Decimal(1_000_000)
            elif row["provider"] == "embedding" and type(input_tokens) is int and input_tokens >= 0:
                actual = Decimal(input_tokens) * Decimal(POLICY["embedding_yuan_per_million"]) / Decimal(1_000_000)
            actual_credits = row["reserved_credits"] if credits is None else max(0, int(credits))
            total = c.execute("SELECT COALESCE(SUM(CASE WHEN status='settled' THEN COALESCE(actual_credits,reserved_credits) ELSE reserved_credits END),0) FROM rag_requests WHERE run_id=? AND provider LIKE 'firecrawl_%'", (self.run_id,)).fetchone()[0]
            if LIMITS_ENFORCED and total - row["reserved_credits"] + actual_credits > POLICY["max_firecrawl_credits"]:
                c.execute("UPDATE rag_requests SET status='uncertain',settled_at=? WHERE request_id=?", (datetime.now(timezone.utc).isoformat(), request_id))
                c.execute("COMMIT")
                raise BudgetError("rag_budget_exhausted")
            c.execute("UPDATE rag_requests SET status='settled',actual_cost=?,actual_credits=?,input_tokens=?,output_tokens=?,settled_at=? WHERE request_id=?",
                      (str(actual), actual_credits, input_tokens, output_tokens, datetime.now(timezone.utc).isoformat(), request_id))
            c.execute("COMMIT")

    def uncertain(self, request_id):
        if not request_id:
            return
        with closing(_db(self.path)) as c:
            c.execute("UPDATE rag_requests SET status='uncertain',settled_at=? WHERE request_id=? AND run_id=? AND status='reserved'", (datetime.now(timezone.utc).isoformat(), request_id, self.run_id))

    def snapshot(self):
        with closing(_db(self.path)) as c:
            rows = [dict(r) for r in c.execute("SELECT request_id,provider,request_type,status,reserved_cost,actual_cost,reserved_credits,actual_credits,units,input_tokens,output_tokens,payload_bytes,created_at,settled_at FROM rag_requests WHERE run_id=? ORDER BY created_at,rowid", (self.run_id,))]
        total_cost = sum((Decimal(r["actual_cost"] if r["status"] == "settled" else r["reserved_cost"]) for r in rows), Decimal(0))
        counts = {name: sum(1 for r in rows if r["provider"] == name) for name in ("model", "embedding", "firecrawl_search", "firecrawl_read")}
        embed_items = sum(r["units"] for r in rows if r["provider"] == "embedding")
        credits = sum((r["actual_credits"] if r["status"] == "settled" and r["actual_credits"] is not None else r["reserved_credits"]) for r in rows if r["provider"].startswith("firecrawl_"))
        limits = {"model_requests": POLICY["max_model_requests"]-counts["model"],
                  "embedding_requests": POLICY["max_embedding_requests"]-counts["embedding"],
                  "embedding_items": POLICY["max_embedding_items"]-embed_items,
                  "firecrawl_searches": POLICY["max_firecrawl_searches"]-counts["firecrawl_search"],
                  "firecrawl_reads": POLICY["max_firecrawl_reads"]-counts["firecrawl_read"],
                  "firecrawl_credits": POLICY["max_firecrawl_credits"]-credits,
                  "yuan": str(max(Decimal(0), Decimal(POLICY["max_cost_yuan"])-total_cost))} if LIMITS_ENFORCED else {
                  "model_requests": None, "embedding_requests": None, "embedding_items": None,
                  "firecrawl_searches": None, "firecrawl_reads": None, "firecrawl_credits": None, "yuan": None}
        return {"run_id": self.run_id, "policy": POLICY, "limits_enforced": LIMITS_ENFORCED,
                "model_requests": counts["model"], "embedding_requests": counts["embedding"],
                "embedding_items": embed_items, "firecrawl_searches": counts["firecrawl_search"], "firecrawl_reads": counts["firecrawl_read"],
                "firecrawl_credits": credits, "cost_yuan_reserved_or_actual": str(total_cost),
                "remaining": limits}
