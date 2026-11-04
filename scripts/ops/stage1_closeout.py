"""Content-verified frozen-state copy, never overwrite or follow links.

The caller must first stop and verify all business writers. This file helper
cannot establish database/application consistency and never claims to do so.
"""
from pathlib import Path
import hashlib
import os
import shutil
import stat

def safe_path(path):
    path=Path(path).absolute()
    if str(path).startswith('\\\\'):
        raise RuntimeError('frozen_network_path_refused')
    for item in [path,*path.parents]:
        if os.path.lexists(item):
            attributes=item.lstat()
            if item.is_symlink() or getattr(attributes,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',1024):
                raise RuntimeError('frozen_source_link_refused')
    return path.resolve()

def file_sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()

def inventory(folder):
    folder = safe_path(folder)
    if not folder.is_dir():
        raise RuntimeError('frozen_source_directory_missing')
    rows = {}
    for base, directories, files in os.walk(folder, followlinks=False):
        for name in [*directories, *files]:
            item = Path(base)/name
            attributes = item.lstat()
            if item.is_symlink() or getattr(attributes, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 1024):
                raise RuntimeError('frozen_source_link_refused')
        for name in files:
            item = Path(base)/name
            rows[item.relative_to(folder).as_posix()] = file_sha(item)
    return rows

def frozen_copy(source, destination):
    source, destination = safe_path(source), safe_path(destination)
    if source == destination or source in destination.parents or destination in source.parents:
        raise RuntimeError('frozen_copy_overlap')
    if os.path.lexists(destination):
        raise RuntimeError('frozen_destination_occupied')
    before = inventory(source)
    shutil.copytree(source, destination)
    if inventory(destination) != before or inventory(source) != before:
        raise RuntimeError('frozen_copy_changed_partial_retained')
    return before
