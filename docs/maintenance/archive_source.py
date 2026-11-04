"""Legacy command proxy; use scripts/release/archive_source.py."""
from pathlib import Path
import runpy
if __name__=='__main__':
    runpy.run_path(str(Path(__file__).resolve().parents[2]/'scripts/release/archive_source.py'),run_name='__main__')
else:
    globals().update(runpy.run_path(str(Path(__file__).resolve().parents[2]/'scripts/release/archive_source.py')))
