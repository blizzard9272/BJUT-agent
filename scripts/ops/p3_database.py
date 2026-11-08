"""Explicit P3.1 migration and server space initialization (no model deployment)."""
import argparse
import json
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'scripts/ops')]


def upgrade(target,domain):
    from operation_lock import exclusive
    from p1_database import assert_target_ready,configuration,write_json
    from alembic.config import Config
    from alembic import command
    from agent.rag_state import setup
    from security.data_domains import initialize_space
    target=Path(target).resolve()
    assert_target_ready(target)
    with exclusive(target.parent/'.in-use.lock'):
        cfg=Config()
        cfg.set_main_option('script_location',str(ROOT/'backend/migrations'))
        cfg.attributes['database_url']=configuration(target)['url']
        command.upgrade(cfg,'p3_0003')
        setup(target)
        value=initialize_space(target,domain)
        descriptor=json.loads(target.read_text('utf-8'))
        descriptor.update(data_domain=value['data_domain'],space_id=value['space_id'])
        write_json(target,descriptor)
    return value


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--target',type=Path,required=True)
    parser.add_argument('--domain',choices=['public','internal_simulated'],required=True)
    args=parser.parse_args()
    print(json.dumps(upgrade(args.target,args.domain),ensure_ascii=False,default=str))
