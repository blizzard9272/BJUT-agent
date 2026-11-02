"""Explicit additive issue-schema upgrade, only for a verified personal target."""
import argparse
from pathlib import Path
import sys
HOME=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(HOME/'app'),str(HOME.parents[2]/'backend')]
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--target',type=Path,required=True)
    args=parser.parse_args()
    from processing_store import upgrade
    upgrade(args.target)
    print('{"processing_schema":1,"upgraded":true}')
