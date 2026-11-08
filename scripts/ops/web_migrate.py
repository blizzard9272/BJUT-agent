"""Upgrade the ledger schema needed by the persistent web quota.

The daily quota groups Firecrawl reservations by `rag_requests.usage_day`
(migration ``p3_0006``). Run this once, immediately before restarting the
service that reads it: the currently running build rejects a newer schema, so
migrating earlier would break requests that are still served by the old code.

    python scripts/ops/web_migrate.py            # show the pending step only
    python scripts/ops/web_migrate.py --apply    # upgrade, then restart 8094
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend' / 'src'))

REVISION = 'p3_0006'
DEFAULT_POLICY = ROOT / 'var' / 'config' / 'cloud-policy.personal.local.json'


def database_url(policy_path):
    policy = json.loads(Path(policy_path).read_text(encoding='utf-8'))
    descriptor = json.loads(Path(policy['target']).read_text(encoding='utf-8'))
    url = Path(descriptor['credentials_file']).read_text(encoding='utf-8').strip()
    return url


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--policy', default=str(DEFAULT_POLICY))
    parser.add_argument('--revision', default=REVISION)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    from alembic import command
    from alembic.config import Config
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import create_engine

    url = database_url(args.policy)
    config = Config()
    config.set_main_option('script_location', str(ROOT / 'backend' / 'migrations'))
    config.attributes['database_url'] = url
    with create_engine(url).connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    print(json.dumps({'current': current, 'target': args.revision, 'applied': False}, ensure_ascii=False))
    if not args.apply:
        print('pass --apply to upgrade; restart the service right after')
        return 2
    command.upgrade(config, args.revision)
    print(json.dumps({'current': args.revision, 'applied': True}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
