"""Explicit additive asset-schema upgrade. No changes to existing documents."""
from pathlib import Path
import sys,argparse
HOME=Path(__file__).resolve().parents[1]
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--target',type=Path,required=True);args=parser.parse_args()
    from persistence.asset_store import upgrade
    upgrade(args.target)
    print('{"asset_schema":2,"upgraded":true}')
