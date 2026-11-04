"""Legacy operations proxy. Configure and install the new project before use."""
from pathlib import Path
import sys, runpy, importlib.util
ops=Path(__file__).resolve().parents[1]/'scripts/ops'
sys.path.insert(0,str(ops))
if __name__=='__main__':
    runpy.run_path(str(ops/'ollama_local.py'),run_name='__main__')
else:
    spec=importlib.util.spec_from_file_location(__name__,ops/'ollama_local.py')
    module=importlib.util.module_from_spec(spec)
    sys.modules[__name__]=module
    spec.loader.exec_module(module)
