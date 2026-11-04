"""Compatibility/protocol adapter to the single standalone document-parser worker."""
from functools import lru_cache
import importlib.util
from core.paths import parser_source_root


def worker_path():
    path=parser_source_root()/'src/worker.py'
    if not path.is_file():raise RuntimeError('parser_worker_missing')
    return path


@lru_cache(maxsize=4)
def _implementation(path):
    spec=importlib.util.spec_from_file_location('bjut_document_parser_worker',path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def __getattr__(name):
    if name.startswith('__'):raise AttributeError(name)
    return getattr(_implementation(str(worker_path())),name)
