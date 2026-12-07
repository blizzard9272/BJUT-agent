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
    "model": "deepseek-v4.1-flash", "embedding_model": "text-embedding-v4",
    "dimensions": 1024, "region": "cn-beijing",
    "model_input_yuan_per_million": "2", "model_output_yuan_per_million": "8",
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


def _column_present(connection, name):
    try:
        rows = connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='rag_requests'").fetchall()
        names = [row[0] if isinstance(row, tuple) else row['column_name'] for row in rows]
        if names:
            return name in names
    except Exception:
        pass
    try:
        rows = connection.execute("PRAGMA table_info(rag_requests)").fetchall()
        return any((row[1] if isinstance(row, tuple) else row['name']) == name for row in rows)
    except Exception:
        return False


def _ensure_model_batch(connection):
    if not _column_present(connection, 'model_batch'):
        connection.execute("ALTER TABLE rag_requests ADD COLUMN model_batch TEXT")


def model_prices(path):
    from security.cloud_scope import configuration
    cloud = configuration(path)
    return (Decimal(cloud.get('input_yuan_per_million', POLICY['model_input_yuan_per_million'])) if cloud else Decimal(POLICY['model_input_yuan_per_million']),
            Decimal(cloud.get('output_yuan_per_million', POLICY['model_output_yuan_per_million'])) if cloud else Decimal(POLICY['model_output_yuan_per_million']))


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
        matches = row is not None and row['policy_json'] == expected
        if row is not None and not matches:
            # A deployment may pin the pre-existing immutable ledger policy.
            # Model prices and cloud batch limits still use their own current
            # authorization checks; this never rewrites policy or usage rows.
            from hashlib import sha256
            filename = os.environ.get('BJUT_RUNTIME_FILE')
            try:
                runtime = json.loads(Path(filename).read_text('utf-8')) if filename else {}
                pin = runtime.get('rag_budget_policy_sha256')
                matches = (Path(runtime['target']).resolve() == self.path.resolve()
                           and runtime['rag_budget_run_id'] == self.run_id
                           and pin == sha256(row['policy_json'].encode()).hexdigest())
            except (OSError, ValueError, KeyError, TypeError):
                matches = False
        if row is None or row["run_id"] != self.run_id or not matches:
            raise BudgetError("rag_budget_unavailable")

    def reserve(self, provider, request_type, *, payload_bytes=0, units=1, max_output_tokens=1200,
                credits=0, model=""):
        from security.data_domains import require_egress
        require_egress(('embedding_document' if request_type=='document' else 'embedding_query')
                       if provider=='embedding' else provider,self.path)
        if provider not in {"model", "embedding", "firecrawl_search", "firecrawl_read"} or type(units) is not int or units < 1:
            raise BudgetError("rag_budget_unavailable")
        if provider == "model":
            input_price, output_price = model_prices(self.path)
            cost = (Decimal(payload_bytes) * input_price
                    + Decimal(max_output_tokens) * output_price) / Decimal(1_000_000)
        elif provider == "embedding":
            cost = Decimal(payload_bytes) * Decimal(POLICY["embedding_yuan_per_million"]) / Decimal(1_000_000)
        else:
            cost = Decimal(0)
        now = datetime.now(timezone.utc).isoformat()
        request_id = uuid4().hex
        from security.cloud_scope import configuration
        cloud = configuration(self.path)
        with closing(_db(self.path)) as c:
            if provider.startswith('firecrawl_'):
                from security import web_scope as _web_scope
                _web_scope.ensure_web_batch(c)
                _web_scope.ensure_usage_day(c)
            if cloud and provider == 'model':
                _ensure_model_batch(c)
            c.execute("BEGIN IMMEDIATE")
            try:
                run = c.execute("SELECT run_id FROM rag_run WHERE singleton=1").fetchone()
                if run is None or run["run_id"] != self.run_id:
                    raise BudgetError("rag_budget_unavailable")
                from security import web_scope
                web = bool(provider.startswith('firecrawl_') and web_scope.SESSION.get())
                if web:
                    # Public-web trial has its own batch and limits; a model batch never funds it.
                    try:
                        web_scope.enforce_limits(c, self.path, provider, credits)
                    except Exception as error:
                        if hasattr(error, 'code'):
                            raise BudgetError(error.code) from None
                        raise
                from security.cloud_scope import configuration as _cloud_configuration
                cloud = _cloud_configuration(self.path)
                if cloud and not web:
                    # Cloud grants are approved per batch; count this batch only,
                    # so a fresh authorization cannot inherit an older batch's usage.
                    count = c.execute("SELECT COUNT(*) FROM rag_requests WHERE provider='model' AND model_batch=?", (cloud['batch_id'],)).fetchone()[0]
                    if provider=='model' and (model != cloud['model'] or (cloud['max_calls'] is not None and count >= cloud['max_calls'])):
                        raise BudgetError('rag_budget_exhausted')
                    if cloud.get('embedding'):
                        from security.cloud_embedding import enforce_budget
                        try:enforce_budget(c,self.path,cloud,provider,model,payload_bytes,units,cost)
                        except Exception as error:
                            if hasattr(error,'code'):raise BudgetError(error.code) from None
                            raise
                    elif provider!='model':raise BudgetError('rag_budget_exhausted')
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
                if web:
                    web_config = web_scope.configuration(self.path)
                    if web_config.get('mode') == 'daily':
                        # Daily quota is grouped by the Asia/Shanghai calendar day,
                        # so restarting the service cannot reset the count.
                        c.execute("UPDATE rag_requests SET usage_day=? WHERE request_id=?",
                                  (web_scope.local_day(), request_id))
                    else:
                        c.execute("UPDATE rag_requests SET web_batch=? WHERE request_id=?",
                                  (web_config['batch_id'], request_id))
                elif cloud and provider == 'model':
                    c.execute("UPDATE rag_requests SET model_batch=? WHERE request_id=?",
                              (cloud['batch_id'], request_id))
                from agent.rag_steps import bind_reservation
                bind_reservation(c, self.path, request_id)
                if cloud and cloud.get('embedding') and provider == 'embedding':
                    from security.cloud_embedding import bind_reservation as bind_embedding
                    bind_embedding(c,request_id)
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
                input_price, output_price = model_prices(self.path)
                actual = (Decimal(input_tokens) * input_price
                          + Decimal(output_tokens) * output_price) / Decimal(1_000_000)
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
        from security.cloud_scope import configuration
        cloud=configuration(self.path)
        from security import web_scope
        web_config=web_scope.configuration(self.path)
        if web_config and web_config.get('mode')=='daily':
            day=web_scope.local_day()
            with closing(_db(self.path)) as c:
                daily=[dict(r) for r in c.execute(
                    "SELECT provider,status,reserved_credits,actual_credits FROM rag_requests "
                    "WHERE provider LIKE 'firecrawl_%' AND usage_day=?", (day,))]
            counts['firecrawl_search']=sum(1 for r in daily if r['provider']=='firecrawl_search')
            counts['firecrawl_read']=sum(1 for r in daily if r['provider']=='firecrawl_read')
            credits=sum(int(r['actual_credits'] if r['status']=='settled' and r['actual_credits'] is not None else r['reserved_credits'] or 0) for r in daily)
        if cloud:
            with closing(_db(self.path)) as c:
                _ensure_model_batch(c)
                row = c.execute("SELECT COUNT(*) FROM rag_requests WHERE provider='model' AND model_batch=?",
                                (cloud['batch_id'],)).fetchone()
            try:
                model_count = int(row[0])
            except (KeyError, TypeError):
                model_count = int(list(row.values())[0])
        else:
            model_count = counts['model']
        web_remaining={}
        if web_config and web_config.get('mode')=='daily':
            caps=web_config.get('daily') or {}
            web_remaining={'firecrawl_searches':max(0,int(caps.get('max_searches',0))-counts['firecrawl_search']),
                'firecrawl_reads':max(0,int(caps.get('max_reads',0))-counts['firecrawl_read']),
                'firecrawl_credits':max(0,int(caps.get('max_credits',0))-credits)}
        if cloud and cloud.get('embedding'):
            batch=cloud['batch_limits']
            return {'run_id':self.run_id,'batch_id':cloud['batch_id'],'limits_enforced':True,
                'policy':{'model':cloud['model'],'embedding_model':cloud['embedding']['model'],
                          'dimensions':cloud['embedding']['dimensions'],'max_model_requests':cloud['max_calls'],**batch},
                'model_requests':model_count,'embedding_requests':counts['embedding'],'embedding_items':embed_items,
                'firecrawl_searches':counts['firecrawl_search'],'firecrawl_reads':counts['firecrawl_read'],
                'firecrawl_credits':credits,'cost_yuan_reserved_or_actual':str(total_cost),
                'remaining':{'model_requests':max(0,cloud['max_calls']-model_count) if cloud['max_calls'] is not None else None,
                    'embedding_requests':batch['max_embedding_requests']-counts['embedding'] if batch['max_embedding_requests'] is not None else None,
                    'embedding_items':batch['max_embedding_items']-embed_items if batch['max_embedding_items'] is not None else None,
                    'embedding_token_upper_bound':batch['max_embedding_token_upper_bound']-sum(r['payload_bytes'] for r in rows if r['provider']=='embedding') if batch['max_embedding_token_upper_bound'] is not None else None,
                    'yuan':str(max(Decimal(0),Decimal(batch['max_cost_yuan'])-total_cost)) if batch['max_cost_yuan'] is not None else None,**web_remaining}}
        return {"run_id": self.run_id, "policy": POLICY, "limits_enforced": LIMITS_ENFORCED, **web_remaining,
                "model_requests": counts["model"], "embedding_requests": counts["embedding"],
                "embedding_items": embed_items, "firecrawl_searches": counts["firecrawl_search"], "firecrawl_reads": counts["firecrawl_read"],
                "firecrawl_credits": credits, "cost_yuan_reserved_or_actual": str(total_cost),
                "remaining": limits}
