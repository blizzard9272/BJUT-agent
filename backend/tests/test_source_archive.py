"""The reviewable source archive includes runtime code and excludes local state."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('source_archive', ROOT / 'scripts/release/archive_source.py')
archive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive)


def test_runtime_and_regression_sources_are_allowed():
    for name in archive.REQUIRED:
        assert archive.allowed_source(name), name
        assert not archive.private_path(name), name
        assert (ROOT / name).is_file(), name


def test_private_state_and_legacy_copies_are_excluded():
    for name in archive.PRIVATE_PROBES:
        assert archive.private_path(name) or not archive.allowed_source(name), name
    for name in ['work/Personal/app/server.py', 'tools/demo.py',
                 'var/archive/interview-20261207/source-before.zip']:
        assert not archive.allowed_source(name)
