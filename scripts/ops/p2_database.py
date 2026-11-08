"""Explicit P2 upgrade, including the PostgreSQL checkpointer's own migrations."""
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'scripts/ops')]
from p1_database import migrate_schema,runtime_database,write_json,assert_target_ready
from agent.rag_state import setup

def upgrade(target):
    from operation_lock import exclusive
    assert_target_ready(target)
    with exclusive(target.parent/'.in-use.lock'):
        migrate_schema(target)
        setup(target)
    return runtime_database(target)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['upgrade']);parser.add_argument('--target',type=Path,required=True)
    args=parser.parse_args();print(json.dumps(upgrade(args.target),ensure_ascii=False))
