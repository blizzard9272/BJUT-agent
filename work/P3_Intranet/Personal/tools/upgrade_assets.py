"""Explicit additive asset-schema upgrade. No changes to existing documents."""
from pathlib import Path
import sys,argparse
HOME=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(HOME/'app'),str(HOME.parents[2]/'backend')]
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--target',type=Path,required=True);args=parser.parse_args()
    from asset_store import upgrade
    upgrade(args.target)
    print('{"asset_schema":2,"upgraded":true}')
