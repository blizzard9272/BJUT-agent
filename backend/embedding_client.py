"""Temporary legacy import proxy; implementation lives in backend/src."""
from pathlib import Path
import sys
source = Path(__file__).resolve().parent / 'src'
if str(source) in sys.path: sys.path.remove(str(source))
sys.path.insert(0, str(source))
import importlib
module = importlib.import_module('integrations.embedding_client')
if __name__ == '__main__':
    import runpy
    runpy.run_module('integrations.embedding_client', run_name='__main__')
else:
    sys.modules[__name__] = module
