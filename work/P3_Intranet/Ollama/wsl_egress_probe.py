"""Compatibility command; canonical implementation is scripts/ops."""
from pathlib import Path
import runpy
if __name__=="__main__":
    runpy.run_path(str(Path(__file__).resolve().parents[3]/"scripts/ops/wsl_egress_probe.py"),run_name="__main__")
