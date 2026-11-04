"""Current phase-closeout acceptance; shared synthetic lifecycle harness, no WSL."""
import argparse
from pathlib import Path
from stage2_acceptance import main
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True)
    main(parser.parse_args().output,phase3=True)
