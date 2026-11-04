"""Create or verify the clean P3.3 personal target without touching prior targets."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
import sys
from uuid import uuid4

from core.paths import runtime_root, required_path
HOME = runtime_root()
ROOT = required_path('BJUT_PROJECT_ROOT')
TARGET_NAME = 'bjut_p1_p33_personal'
P32_DESCRIPTOR = ROOT / 'work' / 'P3_Intranet' / 'Ollama' / 'target.json'


def write_json(path: Path, value: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + '\n', encoding='utf-8')


def initialize() -> dict:
    from p1_database import create_target, configuration, engine_for
    from persistence.postgres_store import engine_for as open_engine

    expected_path = HOME / 'targets' / TARGET_NAME / 'data' / 'bjut.pg.json'
    target_was_present = expected_path.exists()
    target = create_target(TARGET_NAME, home=HOME)
    descriptor = json.loads(target.read_text('utf-8'))
    if not P32_DESCRIPTOR.is_file():
        raise RuntimeError('verified_p32_route_missing')
    old = json.loads(P32_DESCRIPTOR.read_text('utf-8'))
    old_target = Path(old['target']).resolve()
    if not old_target.is_file():
        raise RuntimeError('verified_p32_route_missing')

    with open_engine(str(old_target)).connect() as c:
        route_exists = c.exec_driver_sql("SELECT to_regclass('public.p32_model_route')").scalar()
        if not route_exists:
            raise RuntimeError('verified_p32_route_missing')
        route = c.exec_driver_sql('SELECT * FROM p32_model_route WHERE singleton=1').mappings().first()
        if route is None:
            raise RuntimeError('verified_p32_route_missing')
        route = dict(route)

    with open_engine(str(target)).connect() as c:
        exists = c.exec_driver_sql("SELECT to_regclass('public.p3_space')").scalar()
    created_policy = exists is None
    if created_policy:
        if target_was_present:
            raise RuntimeError('existing_personal_target_missing_policy')
        cfg = __import__('alembic.config', fromlist=['Config']).Config()
        cfg.set_main_option('script_location', str(ROOT / 'backend' / 'migrations'))
        from persistence.postgres_store import configuration as db_configuration
        cfg.attributes['database_url'] = db_configuration(target)['url']
        from alembic import command
        command.upgrade(cfg, 'p3_0004')
        with open_engine(str(target)).begin() as c:
            c.exec_driver_sql('ALTER TABLE p3_space DROP CONSTRAINT IF EXISTS p3_space_data_domain_check')
            c.exec_driver_sql("ALTER TABLE p3_space ADD CONSTRAINT p3_space_data_domain_check CHECK (data_domain IN ('public','internal_simulated','internal_personal') AND (data_domain='public' OR external_allowed=false))")
            ident = uuid4().hex
            c.exec_driver_sql("INSERT INTO p3_space(singleton,space_id,data_domain,external_allowed) VALUES(1,%s,'internal_personal',false)", (ident,))
            c.exec_driver_sql('''INSERT INTO p32_model_route(singleton,endpoint,model,digest,context_tokens,max_output_tokens,verified_tools)
                VALUES(1,%s,%s,%s,%s,%s,%s)''',
                (route['endpoint'], route['model'], route['digest'], route['context_tokens'], route['max_output_tokens'], route['verified_tools']))
    else:
        with open_engine(str(target)).connect() as c:
            policy = c.exec_driver_sql('SELECT * FROM p3_space WHERE singleton=1').mappings().first()
            model_route = c.exec_driver_sql('SELECT * FROM p32_model_route WHERE singleton=1').mappings().first()
            if (policy is None or policy['data_domain'] != 'internal_personal' or policy['external_allowed']
                    or model_route is None or model_route['model'] != route['model']
                    or model_route['digest'] != route['digest']):
                raise RuntimeError('personal_target_state_mismatch')
            ident = policy['space_id']

    descriptor.update({'space_id': ident, 'data_domain': 'internal_personal', 'local_model_only': True})
    write_json(target, descriptor)
    from persistence.portal_store import init_schema
    init_schema(target)
    from agent.rag_state import setup
    setup(target)
    from persistence.conversation_store import upgrade as upgrade_conversations
    upgrade_conversations(target)
    from persistence.processing_store import upgrade as upgrade_processing
    upgrade_processing(target)
    from persistence.asset_store import upgrade as upgrade_assets
    upgrade_assets(target)
    run_id = ensure_budget_run(target, open_engine)

    runtime = HOME / 'runtime' / 'personal.json'
    config = {'target': str(target.resolve()), 'frontend_dist': str((HOME / 'frontend' / 'dist').resolve()),
              'home': str(HOME.resolve()), 'port': 8094, 'data_domain': 'internal_personal',
              'external_allowed': False, 'portal_private_dir': str((HOME / 'private').resolve()),
              'rag_budget_run_id': run_id}
    write_json(runtime, config)
    return {'target_created_or_verified': True, 'policy_initialized_now': created_policy,
            'personal_domain': True, 'external_allowed': False, 'local_model_route_configured': True,
            'p32_target_unchanged': True, 'runtime_config_written': runtime.name}


def ensure_budget_run(target, open_engine) -> str:
    from persistence.rag_budget import POLICY
    policy_json = json.dumps(POLICY, sort_keys=True, separators=(',', ':'))
    with open_engine(str(target.resolve())).begin() as connection:
        row = connection.exec_driver_sql('SELECT run_id,policy_json FROM rag_run WHERE singleton=1').mappings().first()
        if row is None:
            run_id = 'P33-' + uuid4().hex
            connection.exec_driver_sql('INSERT INTO rag_run(singleton,run_id,policy_json,created_at) VALUES(1,%s,%s,%s)',
                                       (run_id, policy_json, datetime.now(timezone.utc).isoformat()))
            return run_id
        if row['policy_json'] != policy_json or not isinstance(row['run_id'], str) or not row['run_id']:
            raise RuntimeError('personal_budget_ledger_mismatch')
        return row['run_id']


if __name__ == '__main__':
    print(json.dumps(initialize(), ensure_ascii=False))
