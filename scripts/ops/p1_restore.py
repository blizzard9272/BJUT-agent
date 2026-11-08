"""Restore exclusively into newly reserved targets. Never clears existing data."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from uuid import uuid4

import psycopg
from psycopg import sql

from operation_lock import exclusive
from p1_database import HOME, RUNTIME, PORT, PG_BIN, bootstrap, sha, validate_target_name, write_json


def _exists(path):
    return os.path.lexists(path)


def _check_backup(folder):
    manifest=json.loads((folder/'manifest.json').read_text('utf-8'))
    expected=manifest['files']
    actual={p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file() and p!=folder/'manifest.json'}
    if set(expected)!=actual or 'database.dump' not in expected:
        raise RuntimeError('Backup file inventory mismatch')
    for name, checksum in expected.items():
        path=folder/name
        if not path.resolve().is_relative_to(folder) or path.is_symlink() or sha(path)!=checksum:
            raise RuntimeError('Backup checksum/path mismatch')
        if name!='database.dump' and not (Path(name).parts[0]=='uploads' and len(Path(name).parts)==2):
            raise RuntimeError('Unsupported backup file path')
    if not (folder/'uploads').is_dir():
        raise RuntimeError('Backup originals directory missing')
    return manifest


def _run_restore(folder, name, password):
    result=subprocess.run([str(PG_BIN/'pg_restore.exe'),'-h','127.0.0.1','-p',str(PORT),
        '-U','bjut_p1_app','-d',name,'--no-owner','--no-acl','--no-comments','--single-transaction',
        str(folder/'database.dump')],env=dict(os.environ,PGPASSWORD=password),capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,timeout=180)
    if result.returncode:
        # Keep database error text out of public reports (may include row data).
        raise RuntimeError('pg_restore failed; partial new target retained, retry with a new name')


def _rows_digest(rows):
    return hashlib.sha256(b''.join(sorted(rows))).hexdigest()


def _verify_archive(folder, connection):
    """Compare every archive COPY row and sequence, including legacy backups.

    pg_restore emits COPY text in the database's own serialization. Comparing
    the same COPY projection avoids float/JSON formatting changes in Python.
    No source database or provider needs to be contacted.
    """
    result=subprocess.run([str(PG_BIN/'pg_restore.exe'),'--data-only','--no-owner',
        '--no-acl','--file=-',str(folder/'database.dump')],capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,timeout=120)
    if result.returncode:raise RuntimeError('Cannot inspect backup data')
    tables={};sequences={};lines=iter(result.stdout.splitlines(keepends=True))
    identifier=rb'[a-z_][a-z_0-9]*'
    for line in lines:
        if line.startswith(b'COPY '):
            match=re.fullmatch(rb'COPY public\.('+identifier+rb') \(('+identifier+rb'(?:, '+identifier+rb')*)\) FROM stdin;\r?\n',line)
            if not match:raise RuntimeError('Unsupported archive COPY layout')
            name=match[1].decode();columns=match[2].decode().split(', ');rows=[]
            for row in lines:
                if row.rstrip(b'\r\n')==b'\\.':break
                rows.append(row.replace(b'\r\n',b'\n'))
            else:raise RuntimeError('Truncated archive COPY data')
            if name in tables:raise RuntimeError('Duplicate archive table')
            tables[name]={'columns':columns,'count':len(rows),'sha256':_rows_digest(rows)}
        elif line.startswith(b'SELECT pg_catalog.setval('):
            match=re.fullmatch(rb"SELECT pg_catalog.setval\('public\.("+identifier+rb")', ([0-9]+), (true|false)\);\r?\n",line)
            if not match:raise RuntimeError('Unsupported archive sequence layout')
            sequences[match[1].decode()]=(int(match[2]),match[3]==b'true')
    actual={r[0] for r in connection.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")}
    if not tables or actual!=set(tables):raise RuntimeError('Restored table inventory mismatch')
    for name,expected in tables.items():
        query=sql.SQL('COPY public.{} ({}) TO STDOUT').format(sql.Identifier(name),sql.SQL(', ').join(map(sql.Identifier,expected['columns'])))
        with connection.cursor().copy(query) as copy:
            rows=b''.join(bytes(block) for block in copy).splitlines(keepends=True)
        if len(rows)!=expected['count'] or _rows_digest(rows)!=expected['sha256']:
            raise RuntimeError('Restored archive table mismatch: '+name)
    for name,expected in sequences.items():
        actual=connection.execute(sql.SQL('SELECT last_value,is_called FROM public.{}').format(sql.Identifier(name))).fetchone()
        if actual!=expected:raise RuntimeError('Restored sequence mismatch: '+name)
    return {'all_equal':True,'tables':tables,'sequences':{k:list(v) for k,v in sequences.items()}}


def restore_new(folder, name, *, home=None, run_id=None):
    validate_target_name(name)
    folder=Path(folder).resolve()
    manifest=_check_backup(folder)
    expected_run_id=manifest['budget']['run_id'] if run_id is None else run_id
    if expected_run_id!=manifest['budget']['run_id']:
        raise RuntimeError('Restore ledger identity mismatch')
    selected=Path(home).resolve() if home else HOME
    root=selected/'targets'/name
    target=root/'data/bjut.pg.json'
    credentials=RUNTIME/'.private'/(name+'.url')
    # The lock lives outside target directories. A rejection must not even
    # create an .in-use.lock or rewrite metadata in an existing target.
    with exclusive(selected/'.target-locks'/(name+'.lock')):
        if _exists(root) or _exists(credentials):
            raise RuntimeError('Restore requires a new unused target; existing files/descriptor refused')
        admin=bootstrap()
        with psycopg.connect(admin,autocommit=True) as control:
            if control.execute('SELECT 1 FROM pg_database WHERE datname=%s',(name,)).fetchone():
                raise RuntimeError('Restore requires a new unused database; existing database refused')
            # Atomic reservation closes the filesystem precheck/create race.
            # CREATE DATABASE is also atomic and never adopts a raced database.
            root.mkdir(parents=False,exist_ok=False)
            state={'status':'restoring','target':str(target.resolve()),'restore_id':uuid4().hex,
                'database':name,'backup':str(folder),'started_at':time.time()}
            write_json(root/'restore-state.json',state)
            try:
                control.execute(sql.SQL('CREATE DATABASE {} OWNER bjut_p1_app TEMPLATE template0 ENCODING {} LC_COLLATE {} LC_CTYPE {}').format(sql.Identifier(name),sql.Literal('UTF8'),sql.Literal('C'),sql.Literal('C')))
                # CREATE must succeed before connecting to or writing this DB.
                with psycopg.connect(admin.rsplit('/',1)[0]+'/'+name,autocommit=True) as created:
                    created.execute('CREATE EXTENSION vector')
                password=(RUNTIME/'.private/app.password').read_text('ascii')
                with credentials.open('x',encoding='utf-8') as handle:
                    handle.write(f'postgresql+psycopg://bjut_p1_app:{password}@127.0.0.1:{PORT}/{name}')
                _run_restore(folder,name,password)
                with psycopg.connect(host='127.0.0.1',port=PORT,dbname=name,user='bjut_p1_app',password=password) as restored:
                    verification=_verify_archive(folder,restored)
                shutil.copytree(folder/'uploads',target.parent/'uploads',dirs_exist_ok=False)
                # Recheck source inventory after pg_restore/copy to catch changes.
                if _check_backup(folder)!=manifest:raise RuntimeError('Backup changed during restore')
                originals={p.name:sha(p) for p in (target.parent/'uploads').iterdir() if p.is_file()}
                expected={Path(k).name:v for k,v in manifest['files'].items() if k.startswith('uploads/')}
                if originals!=expected:raise RuntimeError('Restored original mismatch')
                # Use a private descriptor for existing schema/ledger validators;
                # the public descriptor is never available on an incomplete run.
                pending=target.parent/'.restore.pg.json'
                descriptor={'backend':'postgresql','database':name,'credentials_file':str(credentials),
                    'files_root':str(target.parent/'uploads'),'restore_id':state['restore_id']}
                write_json(pending,descriptor)
                from persistence.postgres_store import assert_schema, runtime_database
                from persistence.rag_budget import RagBudget
                assert_schema(pending)
                runtime=runtime_database(pending)
                if runtime['database']!=name or runtime['pgvector_version']!=manifest['runtime']['pgvector_version']:
                    raise RuntimeError('Restored database identity/extension mismatch')
                if RagBudget(pending,expected_run_id).snapshot()!=manifest['budget']:
                    raise RuntimeError('Restored ledger mismatch')
                write_json(root/'restore-verification.json',verification|{'originals':originals,'ledger_equal':True,'runtime':runtime})
                # A complete state plus the expected public descriptor are both
                # required by launcher/cutover. A crash in between is still safe.
                state.update(status='complete',completed_at=time.time())
                write_json(root/'restore-state.json',state)
                with target.open('x',encoding='utf-8') as handle:
                    handle.write(json.dumps(descriptor,ensure_ascii=False,indent=2)+'\n')
                return target
            except BaseException as error:
                # Never drop/reuse a database or erase any partial file on failure.
                state.update(status='failed',failed_at=time.time(),error_type=type(error).__name__)
                write_json(root/'restore-state.json',state)
                raise
