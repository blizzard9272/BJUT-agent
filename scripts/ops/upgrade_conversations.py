"""Explicit personal-only additive catalogue upgrade. No startup migration."""
import argparse
from pathlib import Path
import sys

HOME = Path(__file__).resolve().parents[1]

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--target', type=Path, required=True)
    args = parser.parse_args()
    from persistence.conversation_store import upgrade, SCHEMA_VERSION
    upgrade(args.target)
    print('{"conversation_schema":' + str(SCHEMA_VERSION) + ',"upgraded":true}')
