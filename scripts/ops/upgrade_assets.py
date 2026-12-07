"""Explicit additive asset-schema upgrade. No changes to existing documents."""
from pathlib import Path
import argparse, json, sys
HOME=Path(__file__).resolve().parents[1]
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--target',type=Path,required=True);args=parser.parse_args()
    from persistence.asset_store import SCHEMA_VERSION, upgrade
    upgrade(args.target)
    print(json.dumps({'asset_schema':SCHEMA_VERSION,'upgraded':True},separators=(',',':')))
