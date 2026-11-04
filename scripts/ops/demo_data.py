"""Complete SQLite/original snapshots. No seed data, migrations or deletion here."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import stat
import re
from uuid import uuid4


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), 'utf-8')
    temporary.replace(path)


def plain(path):
    info = path.lstat()
    if path.is_symlink() or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError('Snapshot refuses symlinks/junctions: ' + str(path))


def originals(directory):
    directory = Path(directory)
    if not directory.exists():
        return {}
    plain(directory)
    result = {}
    for path in sorted(directory.rglob('*')):
        plain(path)
        if path.is_file():
            result[path.relative_to(directory).as_posix()] = digest(path)
    return result


def tables(db):
    """Stable complete old-column snapshots, including BLOB previews/receipts."""
    if not Path(db).exists():
        return {}
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + '?mode=ro', uri=True)) as c:
        c.execute('BEGIN')
        result = {}
        for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
            quoted = '"' + name.replace('"', '""') + '"'
            columns = [r[1] for r in c.execute('PRAGMA table_info(' + quoted + ')')]
            rows = [list(r) for r in c.execute('SELECT * FROM ' + quoted)]
            result[name] = {'columns': columns, 'rows': sorted(rows, key=repr)}
        return result


def assert_preserved(before, after):
    for name, old in before.items():
        new = after[name]
        indices = [new['columns'].index(k) for k in old['columns']]
        projected = sorted([[row[i] for i in indices] for row in new['rows']], key=repr)
        if projected != old['rows']:
            raise ValueError('Migration changed existing rows: ' + name)


def table_summary(snapshot):
    # Persist counts and hashes rather than copying public text/BLOBs into logs.
    return {name: {'rows': len(value['rows']), 'sha256': sha256(repr(value).encode()).hexdigest()}
            for name, value in snapshot.items()}


def copy_bundle(source_db, target):
    """Publish only a verified snapshot; caller must choose a new target."""
    source_db, target = Path(source_db).resolve(), Path(target).resolve()
    if target.exists() or target == source_db.parent:
        raise ValueError('Snapshot target must be new')
    plain(source_db)
    before = tables(source_db)
    files_before = originals(source_db.parent / 'uploads')
    if 'documents' in before:
        for values in before['documents']['rows']:
            row = dict(zip(before['documents']['columns'], values))
            if row['source_kind'] == 'file':
                name = row.get('file_path') or ''
                if (not re.fullmatch(r'[a-f0-9]{32}\.(txt|md|pdf)', name)
                        or files_before.get(name) != row.get('file_sha256')
                        or (source_db.parent / 'uploads' / name).stat().st_size != row.get('file_size')):
                    raise ValueError('Registered original missing or changed; refusing incomplete backup')
    target.mkdir(parents=True, exist_ok=False)
    with closing(sqlite3.connect(source_db.as_uri() + '?mode=ro', uri=True)) as a, closing(sqlite3.connect(target / 'bjut.sqlite3')) as b:
        a.backup(b)
    if (source_db.parent / 'uploads').exists():
        shutil.copytree(source_db.parent / 'uploads', target / 'uploads')
    else:
        (target / 'uploads').mkdir()
    if before != tables(source_db) or before != tables(target / 'bjut.sqlite3'):
        raise ValueError('Database changed while taking snapshot; incomplete snapshot retained')
    if files_before != originals(source_db.parent / 'uploads') or files_before != originals(target / 'uploads'):
        raise ValueError('Originals changed while taking snapshot; incomplete snapshot retained')
    with closing(sqlite3.connect(target / 'bjut.sqlite3')) as c:
        if c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or c.execute('PRAGMA foreign_key_check').fetchall():
            raise ValueError('Snapshot SQLite integrity check failed')
    manifest = {'source_db': str(source_db), 'database_sha256': digest(target / 'bjut.sqlite3'),
                'tables': table_summary(before), 'originals': files_before}
    write_json(target / 'snapshot.json', manifest)
    return manifest


def verify_bundle(directory):
    directory = Path(directory)
    manifest = json.loads((directory / 'snapshot.json').read_text('utf-8'))
    if digest(directory / 'bjut.sqlite3') != manifest['database_sha256'] or originals(directory / 'uploads') != manifest['originals']:
        raise ValueError('Backup integrity mismatch; refusing to reset from it')


def initialize_demo(home, source_db):
    home = Path(home)
    baseline, active = home / 'baseline', home / 'data'
    if not baseline.exists():
        staged = home / ('baseline-incomplete-' + uuid4().hex)
        copy_bundle(source_db, staged)
        staged.rename(baseline)
    verify_bundle(baseline)
    if not active.exists():
        staged = home / ('data-incomplete-' + uuid4().hex)
        copy_bundle(baseline / 'bjut.sqlite3', staged)
        staged.rename(active)
    elif not (active / 'bjut.sqlite3').is_file():
        raise ValueError('Existing demo data directory is incomplete; refusing to overwrite')
    plain(active)
    plain(active / 'bjut.sqlite3')
    if active.resolve().parent != home.resolve():
        raise ValueError('Demo data escaped its controlled home')
    return active / 'bjut.sqlite3'


def reset_demo(home):
    """Explicit reset archives current data; never overwrites or deletes it."""
    home = Path(home)
    plain(home / 'data')
    verify_bundle(home / 'baseline')
    staged = home / ('data-incomplete-' + uuid4().hex)
    copy_bundle(home / 'baseline/bjut.sqlite3', staged)
    archive = home / ('data-before-reset-' + uuid4().hex)
    (home / 'data').rename(archive)
    try:
        staged.rename(home / 'data')
    except BaseException:
        archive.rename(home / 'data')
        raise
    return archive
