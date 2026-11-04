"""Legacy command proxy; does not infer or alter private runtime configuration."""
from pathlib import Path
import sys, runpy
root=Path(__file__).resolve().parents[4]
sys.path.insert(0,str(root/'backend/src'))
sys.path.insert(0,str(root/'tools'))
runpy.run_path(str(root/'tools/p33_setup_retrieval_models.py'),run_name='__main__')
