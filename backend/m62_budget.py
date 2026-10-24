"""Durable M6.2 request and spend guard. The ledger is separate from the app database."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

POLICY = {
    "embedding_model": "text-embedding-v4",
    "answer_model": "qwen3.7-flash-2026-07-15",
    "region": "cn-beijing",
    "max_embedding_requests": 40,
    "max_answer_requests": 5,
    "max_cost_yuan": "2.00",
    "embedding_input_yuan_per_million": "0.5",
    "answer_input_yuan_per_million": "0.2",
    "answer_output_yuan_per_million": "0.8",
    "max_answer_input_bytes": 30000,
    "answer_max_output_tokens": 1500,
}
MILLION = Decimal("1000000")


class M62BudgetError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def evidence_fingerprint(item):
    """Fingerprint only the exact evidence fields sent to the answer model."""
    fields = ("title", "published_at", "source_kind", "file_name", "page_number",
              "admission_year", "locator", "excerpt", "context")
    payload = {field: item.get(field) for field in fields}
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def _scope_list(name):
    try:
        values = json.loads(os.environ.get(name, ""))
    except json.JSONDecodeError:
        values = None
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise M62BudgetError("m62_scope_violation")
    return values


def _connect(path):
    connection = sqlite3.connect(path, timeout=20, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA synchronous=FULL")
    return connection


def initialize_budget_ledger(path, run_id):
    """Create an empty persistent ledger, or verify its immutable run policy."""
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    policy = json.dumps(POLICY, sort_keys=True, separators=(",", ":"))
    with closing(_connect(path)) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("""CREATE TABLE IF NOT EXISTS m62_run (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            run_id TEXT NOT NULL, policy_json TEXT NOT NULL, created_at TEXT NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS m62_requests (
            request_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, provider TEXT NOT NULL,
            request_type TEXT NOT NULL, model TEXT NOT NULL, region TEXT NOT NULL,
            status TEXT NOT NULL, reserved_cost_yuan TEXT NOT NULL, actual_cost_yuan TEXT,
            input_tokens INTEGER, output_tokens INTEGER, payload_bytes INTEGER NOT NULL,
            created_at TEXT NOT NULL, settled_at TEXT)""")
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT run_id,policy_json FROM m62_run WHERE singleton=1").fetchone()
        if row is None:
            c.execute("INSERT INTO m62_run VALUES(1,?,?,?)",
                      (run_id, policy, datetime.now(timezone.utc).isoformat()))
        elif row["run_id"] != run_id or row["policy_json"] != policy:
            c.execute("ROLLBACK")
            raise M62BudgetError("m62_budget_unavailable")
        c.execute("COMMIT")

def _active():
    if os.environ.get("BJUT_M62_REAL_MODE", "").lower() != "true":
        return None
    if os.environ.get("BJUT_M62_PROVIDER_AUTHORIZED", "").lower() != "true":
        raise M62BudgetError("m62_authorization_required")
    value = os.environ.get("BJUT_M62_BUDGET_DB", "").strip()
    run_id = os.environ.get("BJUT_M62_RUN_ID", "").strip()
    path = Path(value).resolve() if value else None
    if not path or not path.is_file() or not run_id:
        raise M62BudgetError("m62_budget_unavailable")
    with closing(_connect(path)) as c:
        row = c.execute("SELECT run_id,policy_json FROM m62_run WHERE singleton=1").fetchone()
    expected = json.dumps(POLICY, sort_keys=True, separators=(",", ":"))
    if row is None or row["run_id"] != run_id or row["policy_json"] != expected:
        raise M62BudgetError("m62_budget_unavailable")
    return path, run_id


def reserve_embedding(texts, text_type, model, region):
    active = _active()
    if active is None:
        return None
    if model != POLICY["embedding_model"] or region != POLICY["region"]:
        raise M62BudgetError("m62_model_region_mismatch")
    if text_type not in {"query", "document"} or not texts:
        raise M62BudgetError("m62_budget_unavailable")
    if text_type == "query":
        if len(texts) != 1 or texts[0] not in set(_scope_list("BJUT_M62_ALLOWED_QUERY_JSON")):
            raise M62BudgetError("m62_scope_violation")
    else:
        allowed_hashes = set(_scope_list("BJUT_M62_ALLOWED_DOCUMENT_SHA256_JSON"))
        if any(sha256(text.encode("utf-8")).hexdigest() not in allowed_hashes for text in texts):
            raise M62BudgetError("m62_scope_violation")
    payload_bytes = sum(len(text.encode("utf-8")) for text in texts) + 512
    cost = Decimal(payload_bytes) * Decimal(POLICY["embedding_input_yuan_per_million"]) / MILLION
    return _reserve(active, "embedding", text_type, model, region, payload_bytes, cost)


def reserve_answer(messages, model, region, max_tokens):
    active = _active()
    if active is None:
        return None
    if model != POLICY["answer_model"] or region != POLICY["region"]:
        raise M62BudgetError("m62_model_region_mismatch")
    try:
        user_message = next(item for item in reversed(messages) if item.get("role") == "user")
        user_payload = json.loads(user_message["content"])
        query = user_payload["question"]
        evidence = user_payload["evidence"]
    except (StopIteration, KeyError, TypeError, json.JSONDecodeError):
        raise M62BudgetError("m62_scope_violation") from None
    if query not in set(_scope_list("BJUT_M62_ALLOWED_ANSWER_JSON")) or not isinstance(evidence, list) or not evidence:
        raise M62BudgetError("m62_scope_violation")
    allowed_evidence = set(_scope_list("BJUT_M62_ALLOWED_EVIDENCE_SHA256_JSON"))
    if any(not isinstance(item, dict) or evidence_fingerprint(item) not in allowed_evidence for item in evidence):
        raise M62BudgetError("m62_scope_violation")
    payload_bytes = len(json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if payload_bytes > POLICY["max_answer_input_bytes"] or max_tokens > POLICY["answer_max_output_tokens"]:
        raise M62BudgetError("m62_budget_payload_limit")
    input_upper = payload_bytes + 512
    cost = (Decimal(input_upper) * Decimal(POLICY["answer_input_yuan_per_million"])
            + Decimal(max_tokens) * Decimal(POLICY["answer_output_yuan_per_million"])) / MILLION
    return _reserve(active, "answer", "qa", model, region, payload_bytes, cost)


def _reserve(active, provider, request_type, model, region, payload_bytes, reserve):
    path, run_id = active
    policy = json.dumps(POLICY, sort_keys=True, separators=(",", ":"))
    with closing(_connect(path)) as c:
        c.execute("BEGIN IMMEDIATE")
        run = c.execute("SELECT run_id,policy_json FROM m62_run WHERE singleton=1").fetchone()
        if run is None or run["run_id"] != run_id or run["policy_json"] != policy:
            c.execute("ROLLBACK")
            raise M62BudgetError("m62_budget_unavailable")
        cap = POLICY["max_embedding_requests"] if provider == "embedding" else POLICY["max_answer_requests"]
        count = c.execute("SELECT COUNT(*) FROM m62_requests WHERE run_id=? AND provider=?",
                          (run_id, provider)).fetchone()[0]
        if count >= cap:
            c.execute("ROLLBACK")
            raise M62BudgetError("m62_budget_exhausted")
        exposure = Decimal("0")
        for item in c.execute("SELECT status,reserved_cost_yuan,actual_cost_yuan FROM m62_requests WHERE run_id=?",
                              (run_id,)):
            exposure += Decimal(item["actual_cost_yuan"] if item["status"] == "settled"
                                else item["reserved_cost_yuan"])
        if exposure + reserve > Decimal(POLICY["max_cost_yuan"]):
            c.execute("ROLLBACK")
            raise M62BudgetError("m62_budget_exhausted")
        request_id = uuid4().hex
        c.execute("""INSERT INTO m62_requests(request_id,run_id,provider,request_type,model,region,
            status,reserved_cost_yuan,payload_bytes,created_at) VALUES(?,?,?,?,?,?,'reserved',?,?,?)""",
            (request_id, run_id, provider, request_type, model, region, str(reserve), payload_bytes,
             datetime.now(timezone.utc).isoformat()))
        c.execute("COMMIT")
    return request_id

@contextmanager
def _ledger_transaction():
    active = _active()
    if active is None:
        raise M62BudgetError("m62_budget_unavailable")
    path, run_id = active
    with closing(_connect(path)) as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            row = c.execute("SELECT run_id FROM m62_run WHERE singleton=1").fetchone()
            if row is None or row["run_id"] != run_id:
                raise M62BudgetError("m62_budget_unavailable")
            yield c, run_id
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise


def mark_uncertain(request_id):
    if request_id is None:
        return
    with _ledger_transaction() as (c, _):
        c.execute("""UPDATE m62_requests SET status='uncertain',settled_at=?
                     WHERE request_id=? AND status='reserved'""",
                  (datetime.now(timezone.utc).isoformat(), request_id))


def settle_request(request_id, *, input_tokens, output_tokens=0):
    if request_id is None:
        return
    if (type(input_tokens) is not int or input_tokens < 0
            or type(output_tokens) is not int or output_tokens < 0):
        mark_uncertain(request_id)
        return
    with _ledger_transaction() as (c, run_id):
        row = c.execute("SELECT provider FROM m62_requests WHERE request_id=? AND run_id=?",
                        (request_id, run_id)).fetchone()
        if row is None:
            raise M62BudgetError("m62_budget_unavailable")
        if row["provider"] == "embedding":
            actual = Decimal(input_tokens) * Decimal(POLICY["embedding_input_yuan_per_million"]) / MILLION
        else:
            actual = (Decimal(input_tokens) * Decimal(POLICY["answer_input_yuan_per_million"])
                      + Decimal(output_tokens) * Decimal(POLICY["answer_output_yuan_per_million"])) / MILLION
        c.execute("""UPDATE m62_requests SET status='settled',actual_cost_yuan=?,input_tokens=?,
                     output_tokens=?,settled_at=? WHERE request_id=?""",
                  (str(actual), input_tokens, output_tokens, datetime.now(timezone.utc).isoformat(), request_id))


def ledger_snapshot(path, run_id):
    with closing(_connect(Path(path).resolve())) as c:
        run = c.execute("SELECT run_id,policy_json FROM m62_run WHERE singleton=1").fetchone()
        policy = json.dumps(POLICY, sort_keys=True, separators=(",", ":"))
        if run is None or run["run_id"] != run_id or run["policy_json"] != policy:
            raise M62BudgetError("m62_budget_unavailable")
        rows = [dict(r) for r in c.execute("""SELECT provider,request_type,status,model,region,
            reserved_cost_yuan,actual_cost_yuan,input_tokens,output_tokens,payload_bytes,created_at,settled_at
            FROM m62_requests WHERE run_id=? ORDER BY created_at,rowid""", (run_id,))]
    exposure = sum((Decimal(r["actual_cost_yuan"] if r["status"] == "settled"
                            else r["reserved_cost_yuan"]) for r in rows), Decimal("0"))
    providers = {}
    for name, cap in (("embedding", POLICY["max_embedding_requests"]),
                      ("answer", POLICY["max_answer_requests"])):
        own = [r for r in rows if r["provider"] == name]
        providers[name] = {"requests": len(own), "cap": cap,
                           "settled": sum(r["status"] == "settled" for r in own),
                           "uncertain": sum(r["status"] == "uncertain" for r in own)}
    return {"run_id": run_id, "policy": POLICY, "requests": rows,
            "reserved_or_actual_cost_yuan": str(exposure),
            "budget_remaining_yuan": str(max(Decimal("0"), Decimal(POLICY["max_cost_yuan"]) - exposure)),
            "by_provider": providers}
