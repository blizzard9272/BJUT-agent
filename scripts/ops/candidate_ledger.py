"""Read-only candidate-graph ledger and effective call limits."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path

from agent.cloud_intent import GRAPH_VERSION
from agent.rag_graph import (CANDIDATE_MAX_ANSWER_CALLS,
                             CANDIDATE_MAX_CORRECTION_CALLS,
                             CANDIDATE_MAX_RETRIEVAL_BATCHES)
from agent.rag_graph import CANDIDATE_MAX_SEMANTIC_REVIEW_CALLS
from agent.rag_state import connect
from persistence.rag_budget import RagBudget


def _digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def acceptance_preflight(target: Path) -> dict:
    """Validate the bounded local handoff without making a provider request."""
    manifest_path = Path(os.environ.get("BJUT_CANDIDATE_ACCEPTANCE_FILE", ""))
    if (os.environ.get("BJUT_PROVIDER_CALLS_ALLOWED") != "true"
            or not manifest_path.is_file()):
        raise RuntimeError("candidate_real_acceptance_not_enabled")
    manifest = json.loads(manifest_path.read_text("utf-8"))
    expected_purpose = {
        "cloud-multisource-v3": "langgraph_step3_real_acceptance",
        "cloud-multisource-v4": "langgraph_step4_real_acceptance",
    }.get(GRAPH_VERSION)
    questions = manifest.get("allowed_questions")
    limits = manifest.get("limits") or {}
    runtime_path = Path(os.environ.get("BJUT_RUNTIME_FILE", ""))
    cloud_path = Path(os.environ.get("BJUT_CLOUD_POLICY_FILE", ""))
    web_path = Path(os.environ.get("BJUT_WEB_POLICY_FILE", ""))
    if (manifest.get("version") != 1 or manifest.get("approved") is not True
            or expected_purpose is None
            or manifest.get("purpose") != expected_purpose
            or manifest.get("graph_version") != GRAPH_VERSION
            or not isinstance(questions, list) or not questions
            or any(not isinstance(question, str) or not question.strip() for question in questions)
            or type(limits.get("max_parent_requests")) is not int
            or not 1 <= limits["max_parent_requests"] <= len(questions)
            or Path(manifest.get("target", "")).resolve() != target.resolve()
            or Path(manifest.get("runtime_file", "")).resolve() != runtime_path.resolve()
            or not runtime_path.is_file() or not cloud_path.is_file() or not web_path.is_file()):
        raise RuntimeError("candidate_acceptance_manifest_invalid")
    expires = datetime.fromisoformat(str(manifest.get("expires_at", "")).replace("Z", "+00:00"))
    if expires.tzinfo is None or datetime.now(timezone.utc) >= expires.astimezone(timezone.utc):
        raise RuntimeError("candidate_acceptance_expired")
    runtime = json.loads(runtime_path.read_text("utf-8"))
    if (Path(runtime.get("target", "")).resolve() != target.resolve()
            or runtime.get("port") != manifest.get("app_port") or runtime.get("port") == 8094):
        raise RuntimeError("candidate_acceptance_runtime_mismatch")
    if (_digest(cloud_path) != manifest.get("cloud_policy_sha256")
            or _digest(web_path) != manifest.get("web_policy_sha256")):
        raise RuntimeError("candidate_acceptance_policy_changed")

    from security import cloud_scope, web_scope
    cloud = cloud_scope.configuration(target)
    web = web_scope.configuration(target)
    if (set(map(int, cloud.get("documents", {}))) != set(manifest.get("allowed_document_ids") or [])
            or cloud.get("max_calls") != limits.get("max_model_calls")
            or cloud.get("embedding") is not None
            or web.get("batch_id") != manifest.get("web_batch_id", "LANGGRAPH-STEP2-WEB-20261110")
            or web.get("max_searches") != limits.get("max_firecrawl_searches")
            or web.get("max_reads") != limits.get("max_firecrawl_reads")
            or web.get("max_credits") != limits.get("max_firecrawl_credits")):
        raise RuntimeError("candidate_acceptance_limits_mismatch")

    from persistence.postgres_store import engine_for
    with engine_for(str(target.resolve())).connect() as connection:
        actual_system = str(connection.exec_driver_sql(
            "SELECT system_identifier FROM pg_control_system()").scalar_one())
        model_used = int(connection.exec_driver_sql(
            "SELECT COUNT(*) FROM rag_requests WHERE provider='model' AND model_batch=%s",
            (cloud["batch_id"],)).scalar_one())
        started = manifest.get("started_at")
        since = datetime.fromisoformat(started).timestamp() if started else 0
        if started and (datetime.fromisoformat(started).tzinfo is None or since > datetime.now(timezone.utc).timestamp()):
            raise RuntimeError("candidate_acceptance_start_invalid")
        parent_used = int(connection.exec_driver_sql(
            "SELECT COUNT(*) FROM p2_requests "
            "WHERE input_json::jsonb->>'graph_version'=%s AND created_at >= %s",
            (GRAPH_VERSION, since)).scalar_one())
        rows = list(connection.exec_driver_sql(
            "SELECT provider,COUNT(*) AS n,COALESCE(SUM(COALESCE(actual_credits,reserved_credits)),0) AS credits "
            "FROM rag_requests WHERE web_batch=%s GROUP BY provider", (web["batch_id"],)).mappings())
        web_used = {row["provider"]: int(row["n"]) for row in rows}
        credit_used = sum(int(row["credits"]) for row in rows)
    if (actual_system != manifest.get("database_system_identifier")
            or actual_system == manifest.get("forbidden_database_system_identifier")):
        raise RuntimeError("candidate_acceptance_database_identity_mismatch")
    remaining = {
        "parent_requests": limits["max_parent_requests"] - parent_used,
        "model_calls": limits["max_model_calls"] - model_used,
        "firecrawl_searches": limits["max_firecrawl_searches"] - web_used.get("firecrawl_search", 0),
        "firecrawl_reads": limits["max_firecrawl_reads"] - web_used.get("firecrawl_read", 0),
        "firecrawl_credits": limits["max_firecrawl_credits"] - credit_used,
    }
    required_model_calls = (1 + CANDIDATE_MAX_ANSWER_CALLS
                            + CANDIDATE_MAX_SEMANTIC_REVIEW_CALLS
                            + CANDIDATE_MAX_CORRECTION_CALLS)
    if (remaining["parent_requests"] < 1 or remaining["model_calls"] < required_model_calls
            or remaining["firecrawl_searches"] < 1 or remaining["firecrawl_reads"] < 1):
        raise RuntimeError("candidate_acceptance_budget_exhausted")
    return {
        "authorized": True,
        "approval_ref": manifest["approval_ref"],
        "graph_version": GRAPH_VERSION,
        "app_port": runtime["port"],
        "database_system_identifier": actual_system,
        "daily_database_identity_rejected": True,
        "allowed_document_ids": manifest["allowed_document_ids"],
        "allowed_question_count": len(questions),
        "embedding_enabled": False,
        "remaining": remaining,
        "expires_at": manifest["expires_at"],
    }


def ledger(target: Path, request_id: str | None) -> list[dict]:
    where = "WHERE a.request_id=%s" if request_id else ""
    params = (request_id,) if request_id else ()
    direction = "ASC" if request_id else "DESC"
    with connect(target) as connection:
        rows = connection.execute(f"""SELECT a.request_id AS parent_request_id,
            a.step_key,a.attempt,a.ledger_id,r.provider,r.request_type,r.status,
            r.units,r.reserved_credits,r.actual_credits,r.input_tokens,r.output_tokens,
            r.created_at,r.settled_at
            FROM p2_attempts a JOIN rag_requests r ON r.request_id=a.ledger_id
            {where} ORDER BY r.created_at {direction},a.ledger_id {direction} LIMIT 200""",
                                  params).fetchall()
    return [dict(row) for row in rows]


def limits(target: Path) -> dict:
    from security import cloud_scope, web_scope
    cloud = cloud_scope.configuration(target)
    run_id = os.environ.get("BJUT_RAG_RUN_ID")
    if not run_id:
        runtime_path = Path(os.environ.get("BJUT_RUNTIME_FILE", ""))
        if runtime_path.is_file():
            run_id = json.loads(runtime_path.read_text("utf-8")).get("rag_budget_run_id")
    value = {
        "graph_version": GRAPH_VERSION,
        "per_parent_request": {
            "intent_model_calls": 1,
            "answer_model_calls": CANDIDATE_MAX_ANSWER_CALLS,
            "semantic_review_model_calls": CANDIDATE_MAX_SEMANTIC_REVIEW_CALLS,
            "correction_model_calls": CANDIDATE_MAX_CORRECTION_CALLS,
            "retrieval_batches": CANDIDATE_MAX_RETRIEVAL_BATCHES,
            "embedding_requests": CANDIDATE_MAX_RETRIEVAL_BATCHES if cloud and cloud.get("embedding") else 0,
            "total_model_attempts_hard_cap": 7,
            **web_scope.request_limits(),
        },
        "cumulative_ledger": RagBudget(target, run_id=run_id).snapshot(),
    }
    if os.environ.get("BJUT_CANDIDATE_ACCEPTANCE_FILE"):
        value["real_acceptance"] = acceptance_preflight(target)
    return value


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True, type=Path)
    parser.add_argument("--request-id")
    parser.add_argument("--limits", action="store_true")
    parser.add_argument("--acceptance-preflight", action="store_true")
    args = parser.parse_args()
    if args.request_id and (len(args.request_id) != 32 or
                            any(char not in "0123456789abcdef" for char in args.request_id)):
        parser.error("--request-id must be 32 lowercase hexadecimal characters")
    result = {"target": str(args.target.resolve())}
    if args.acceptance_preflight:
        result["real_acceptance"] = acceptance_preflight(args.target)
    if args.limits:
        result["limits"] = limits(args.target)
    if args.request_id or not (args.limits or args.acceptance_preflight):
        result["attempts"] = ledger(args.target, args.request_id)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
