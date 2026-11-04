"""Temporary legacy import proxy; implementation lives in backend/src."""
from pathlib import Path
import sys
source = Path(__file__).resolve().parent / 'src'
if str(source) in sys.path: sys.path.remove(str(source))
sys.path.insert(0, str(source))
from api.application import create_app
if __name__ == '__main__':
    raise RuntimeError('Use installed main:create_app and explicit deployment paths')
