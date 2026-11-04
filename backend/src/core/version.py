"""Package compatibility version; product launches validate the explicit root VERSION."""
from importlib.metadata import version
from pathlib import Path
import re

APP_VERSION = version('bjut-campus-backend')

def product_version(path: Path) -> str:
    value=Path(path).read_text('utf-8-sig').strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?',value):
        raise RuntimeError('product_version_invalid')
    if value!=APP_VERSION:
        raise RuntimeError('package_product_version_mismatch')
    return value
