"""Manage the persistent public-web configuration (one-time admin action).

Daily mode never expires: `enabled` opens or closes the capability, the allowed
domains stay fixed, per-request limits cap one answer, and the daily quota is
counted per Asia/Shanghai calendar day from the request ledger. Trial policies
(version 1) keep their own approval and expiry; this tool never edits them.

Examples:
    python scripts/ops/web_service.py template
    python scripts/ops/web_service.py status
    python scripts/ops/web_service.py enable --approve
    python scripts/ops/web_service.py disable --approve
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend' / 'src'))

DEFAULT_POLICY = ROOT / 'var' / 'config' / 'cloud-policy.personal.local.json'
DEFAULT_OUT = ROOT / 'var' / 'config' / 'web-policy.personal.local.json'

TEMPLATE = {
    'version': 2,
    'enabled': True,
    'domains': ['bjut.edu.cn'],
    'limits': {'searches_per_request': 2, 'reads_per_request': 3,
               'tool_rounds': 5, 'timeout_seconds': 25},
    'daily': {'max_searches': 20, 'max_reads': 40, 'max_credits': 60},
}


def _policy_path(value):
    return Path(value or DEFAULT_OUT)


def backup_existing(path):
    """Keep any earlier policy (including a trial batch) as its own record."""
    if not path.is_file():
        return None
    stamp = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%dT%H%M%S')
    copy = path.with_name(path.stem + '.before-' + stamp + path.suffix)
    copy.write_bytes(path.read_bytes())
    return copy


def write_config(path, enabled, domains, searches, reads, rounds, timeout, daily):
    value = json.loads(json.dumps(TEMPLATE))
    value['enabled'] = enabled
    value['domains'] = domains
    value['limits'] = {'searches_per_request': searches, 'reads_per_request': reads,
                       'tool_rounds': rounds, 'timeout_seconds': timeout}
    value['daily'] = daily
    path.parent.mkdir(parents=True, exist_ok=True)
    kept = backup_existing(path)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return value, kept


def status(policy_path, cloud_policy):
    path = _policy_path(policy_path)
    if not path.is_file():
        print(json.dumps({'configured': False, 'path': str(path)}, ensure_ascii=False, indent=2))
        return 0
    value = json.loads(path.read_text(encoding='utf-8'))
    summary = {'configured': True, 'path': str(path), 'mode': 'daily' if value.get('version') == 2 else 'trial',
               'enabled': value.get('enabled', value.get('approved')), 'domains': value.get('domains')}
    if value.get('version') == 2:
        summary['limits'] = value.get('limits')
        summary['daily'] = value.get('daily')
        summary['day'] = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
        summary['usage'] = today_usage(cloud_policy, summary['day'])
    else:
        summary['expires_at'] = value.get('expires_at')
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def today_usage(cloud_policy, day):
    """Read today's firecrawl ledger through the same DB the service uses."""
    try:
        target = json.loads(Path(cloud_policy).read_text(encoding='utf-8'))['target']
        descriptor = json.loads(Path(target).read_text(encoding='utf-8'))
        url = Path(descriptor['credentials_file']).read_text(encoding='utf-8').strip()
        url = url.replace('postgresql+psycopg://', 'postgresql://')
        import psycopg
        from psycopg.rows import dict_row
        with psycopg.connect(url, row_factory=dict_row) as c:
            rows = c.execute(
                "SELECT provider,COUNT(*) AS n,COALESCE(SUM(COALESCE(actual_credits,reserved_credits)),0) AS credits "
                "FROM rag_requests WHERE usage_day=%s AND provider LIKE 'firecrawl_%%' GROUP BY provider",
                (day,)).fetchall()
        usage = {'firecrawl_search': 0, 'firecrawl_read': 0, 'credits': 0}
        for row in rows:
            usage[row['provider']] = row['n']
            usage['credits'] += int(row['credits'] or 0)
        return usage
    except Exception as error:
        return {'unavailable': type(error).__name__}


def run(args):
    if args.command == 'template':
        print(json.dumps(TEMPLATE, ensure_ascii=False, indent=2))
        return 0
    path = _policy_path(args.policy)
    if args.command == 'status':
        return status(args.policy, args.cloud_policy)
    if not args.approve:
        print(json.dumps({'error': 'pass --approve to write the service configuration'}, ensure_ascii=False))
        return 2
    if args.command == 'enable':
        value, kept = write_config(path, True, args.domains.split(',') if args.domains else TEMPLATE['domains'],
                                   args.searches, args.reads, args.rounds, args.timeout,
                                   {'max_searches': args.daily_searches, 'max_reads': args.daily_reads,
                                    'max_credits': args.daily_credits})
        print(json.dumps({'enabled': True, 'path': str(path), 'daily': value['daily'],
                          'kept_previous': str(kept) if kept else None}, ensure_ascii=False))
        return 0
    if args.command == 'disable':
        if not path.is_file():
            print(json.dumps({'error': 'no configuration to disable', 'path': str(path)}, ensure_ascii=False))
            return 2
        value = json.loads(path.read_text(encoding='utf-8'))
        if value.get('version') != 2:
            print(json.dumps({'error': 'trial policies are not edited by this tool', 'path': str(path)},
                             ensure_ascii=False))
            return 2
        value['enabled'] = False
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({'enabled': False, 'path': str(path)}, ensure_ascii=False))
        return 0
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('template', 'status', 'enable', 'disable'))
    parser.add_argument('--policy', help='service config file (default var/config/web-policy.personal.local.json)')
    parser.add_argument('--cloud-policy', default=str(DEFAULT_POLICY))
    parser.add_argument('--approve', action='store_true')
    parser.add_argument('--domains', help='comma-separated official domains')
    parser.add_argument('--searches', type=int, default=1)
    parser.add_argument('--reads', type=int, default=3)
    parser.add_argument('--rounds', type=int, default=5)
    parser.add_argument('--timeout', type=int, default=25)
    parser.add_argument('--daily-searches', type=int, default=20)
    parser.add_argument('--daily-reads', type=int, default=40)
    parser.add_argument('--daily-credits', type=int, default=60)
    return run(parser.parse_args(argv))


if __name__ == '__main__':
    raise SystemExit(main())
