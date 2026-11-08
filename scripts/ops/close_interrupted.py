"""Close interrupted conversation requests as real failures.

A request may be left in `running`/`ready` when the service dies between
creating the request and finishing it. This tool only closes a request after it
proves there is no execution lease, no recorded step and no provider call for
it; it writes the same failure result the product would have written, keeps the
original row and never fabricates an answer.

Dry run by default; pass --apply to write.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend' / 'src'))

DEFAULT_POLICY = ROOT / 'var' / 'config' / 'cloud-policy.personal.local.json'
CODE = 'rag_interrupted'


def target_of(policy_path):
    return json.loads(Path(policy_path).read_text(encoding='utf-8'))['target']


def database_url(target):
    descriptor = json.loads(Path(target).read_text(encoding='utf-8'))
    url = Path(descriptor['credentials_file']).read_text(encoding='utf-8').strip()
    return url.replace('postgresql+psycopg://', 'postgresql://')


def pending(connection):
    return connection.execute(
        "SELECT request_id,thread_id,query,status FROM p2_requests "
        "WHERE status IN ('running','ready') AND result_json IS NULL ORDER BY created_at").fetchall()


def busy_threads(connection, thread_ids):
    from hashlib import sha256
    if not thread_ids:
        return set()
    keys = {int.from_bytes(sha256(('p33-conversation:' + tid).encode()).digest()[:8], 'big', signed=True): tid
            for tid in thread_ids}
    rows = connection.execute(
        "SELECT classid::text AS hi,objid::text AS lo FROM pg_locks WHERE locktype='advisory'").fetchall()
    held = set()
    for row in rows:
        key = ((int(row['hi']) << 32) | int(row['lo'])) & 0xFFFFFFFFFFFFFFFF
        held.add(key - (1 << 64) if key >= (1 << 63) else key)
    return {keys[key] for key in held if key in keys}


def executed(connection, request_id, tables):
    if 'rag_steps' in tables:
        row = connection.execute('SELECT 1 FROM rag_steps WHERE request_id=%s LIMIT 1', (request_id,)).fetchone()
        if row:
            return 'step'
    row = connection.execute('SELECT 1 FROM rag_requests WHERE request_id=%s LIMIT 1', (request_id,)).fetchone()
    return 'provider_call' if row else None


def run(policy_path, apply=False):
    from agent.rag_graph import error_result
    from security.data_domains import space_context
    import psycopg
    from psycopg.rows import dict_row

    target = target_of(policy_path)
    closed, skipped = [], []
    with psycopg.connect(database_url(target), row_factory=dict_row) as c:
        tables = {row['table_name'] for row in c.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public'").fetchall()}
        rows = pending(c)
        busy = busy_threads(c, {row['thread_id'] for row in rows})
        for row in rows:
            reason = 'lease' if row['thread_id'] in busy else executed(c, row['request_id'], tables)
            if reason:
                skipped.append({'request_id': row['request_id'], 'reason': reason})
                continue
            with space_context(target):
                result = error_result(row['query'], CODE)
            closed.append({'request_id': row['request_id'], 'status': row['status'], 'code': CODE})
            if apply:
                c.execute(
                    "UPDATE p2_requests SET status='done', error_code=%s, result_json=%s "
                    "WHERE request_id=%s AND status IN ('running','ready') AND result_json IS NULL",
                    (CODE, json.dumps(result, ensure_ascii=False), row['request_id']))
        if apply:
            c.commit()
    print(json.dumps({'applied': apply, 'closed': closed, 'skipped': skipped}, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--policy', default=str(DEFAULT_POLICY))
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    return run(args.policy, args.apply)


if __name__ == '__main__':
    raise SystemExit(main())
