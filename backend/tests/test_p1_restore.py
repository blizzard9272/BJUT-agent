"""Opt-in real-PG restore safety regression; never mutates the active target.

BJUT_P1_RESTORE_TESTS=1, BJUT_P1_RESTORE_EVIDENCE=<new evidence directory>.
Every database name is unique to a run; failed targets are deliberately retained.
"""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import psycopg
from psycopg import sql
import pytest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tools'))
from p1_database import (HOME,RUNTIME,bootstrap,create_target,import_snapshot,sha,
    target_manifest,write_json,assert_target_ready)
from p1_demo import ACTIVE,restore,start
import p1_restore
from postgres_store import engine_for
from rag_budget import RagBudget

pytestmark=pytest.mark.skipif(os.environ.get('BJUT_P1_RESTORE_TESTS')!='1',reason='Requires disposable real PostgreSQL restore targets')
BACKUP=HOME/'backups/20261019T132331-c6405897'
FROZEN=Path(json.loads((HOME/'frozen-source.json').read_text('utf-8'))['path'])
RUN='BJUT-RAG-20261018-1'
PREFIX='bjut_p1_rf_'+uuid4().hex[:10]+'_'
PYTHON=ROOT/'backend/.venv/Scripts/python.exe'
OUT=Path(os.environ.get('BJUT_P1_RESTORE_EVIDENCE',ROOT/'work/P1_PostgreSQL/restorefix_20261019'))

def name(kind):return PREFIX+kind
def path(kind):return HOME/'targets'/name(kind)/'data/bjut.pg.json'
def tree(root):
    # Windows forbids reading the locked byte. Check lock metadata separately;
    # every other file, including originals/credentials, uses a byte hash.
    return {p.relative_to(root).as_posix():({'size':p.stat().st_size,'mtime_ns':p.stat().st_mtime_ns} if p.name=='.in-use.lock' else sha(p)) for p in root.rglob('*') if p.is_file()} if root.exists() else {}
def snapshot(target):
    root=target.parent.parent
    value={'files':tree(root),'active_sha256':sha(ACTIVE)}
    if target.exists():
        value['data']=target_manifest(target)
        with engine_for(str(target.resolve())).connect() as c:
            seq=c.exec_driver_sql("SELECT sequencename FROM pg_sequences WHERE schemaname='public'").scalars().all()
            value['sequences']={n:list(c.exec_driver_sql(f'SELECT last_value,is_called FROM "{n}"').one()) for n in seq}
    credentials=RUNTIME/'.private'/(root.name+'.url')
    value['credentials_sha256']=sha(credentials) if credentials.exists() else None
    return value
def evidence(kind,**values):write_json(OUT/(kind+'.json'),values)
def reject_unchanged(kind,target):
    before=snapshot(target)
    with pytest.raises((RuntimeError,FileExistsError)) as failure:restore(BACKUP,target.parent.parent.name)
    after=snapshot(target)
    evidence(kind,target=str(target),before=before,after=after,error=str(failure.value),unchanged=before==after)
    assert before==after
def empty(kind):
    target=create_target(name(kind));(target.parent/'uploads').mkdir(exist_ok=True)
    return target
def sentinel(target,title='RESTORE_FIX_SENTINEL'):
    with engine_for(str(target.resolve())).begin() as c:
        c.exec_driver_sql("INSERT INTO documents(title,body,source_kind,url,collected_at,content_fingerprint) VALUES(%s,'Isolated restore safety probe','web',%s,'2026-10-19',%s)",(title,'https://www.bjut.edu.cn/'+title,title))

@pytest.fixture(autouse=True)
def protect_live(monkeypatch):
    monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED','false')
    monkeypatch.setenv('BJUT_EMBEDDING_ENABLED','false')
    selector=ACTIVE.read_bytes()
    yield
    assert ACTIVE.read_bytes()==selector

def test_receipt_target_refused():
    target=create_target(name('receipt'));import_snapshot(target,FROZEN)
    reject_unchanged('receipt',target)

def test_no_receipt_business_data_refused():
    target=empty('document');sentinel(target)
    with engine_for(str(target.resolve())).connect() as c:
        assert c.exec_driver_sql('SELECT count(*) FROM p1_migrations').scalar_one()==0
        assert c.exec_driver_sql('SELECT count(*) FROM documents').scalar_one()==1
    reject_unchanged('no-receipt-document',target)

def test_ledger_only_refused():
    target=empty('ledger')
    with engine_for(str(target.resolve())).begin() as c:
        policy=json.dumps(__import__('rag_budget').POLICY,sort_keys=True,separators=(',',':'))
        c.exec_driver_sql('INSERT INTO rag_run VALUES(1,%s,%s,%s)',(RUN,policy,'2026-10-19'))
    budget=RagBudget(target,RUN);request=budget.reserve('model','MOCK-restore-ledger-only',payload_bytes=0)
    budget.settle(request,input_tokens=0,output_tokens=0)
    with engine_for(str(target.resolve())).connect() as c:
        assert c.exec_driver_sql('SELECT count(*) FROM documents').scalar_one()==0
        assert c.exec_driver_sql('SELECT count(*) FROM rag_requests').scalar_one()==1
        assert c.exec_driver_sql('SELECT count(*) FROM p1_migrations').scalar_one()==0
    reject_unchanged('ledger-only',target)

def test_originals_only_refused():
    target=path('originals');(target.parent/'uploads').mkdir(parents=True)
    (target.parent/'uploads/sentinel.txt').write_bytes(b'Keep this original unchanged')
    reject_unchanged('originals-only',target)
    assert not target.exists()

def test_existing_empty_schema_refused():
    target=empty('schema')
    reject_unchanged('empty-schema',target)
    (target.parent/'uploads/only-original.txt').write_bytes(b'original-only in real PostgreSQL target')
    with engine_for(str(target.resolve())).connect() as c:
        assert all(c.exec_driver_sql(f'SELECT count(*) FROM {table}').scalar_one()==0 for table in ('documents','rag_requests','p1_migrations'))
    reject_unchanged('pg-originals-only',target)

def test_existing_empty_directory_refused():
    target=path('directory');target.parent.parent.mkdir()
    reject_unchanged('empty-directory',target)

def test_orphan_credentials_refused():
    target=path('credentials');credentials=RUNTIME/'.private'/(name('credentials')+'.url')
    credentials.write_text('isolated-placeholder-not-a-secret',encoding='utf-8')
    reject_unchanged('orphan-credentials',target)
    assert not target.parent.parent.exists()

def test_database_without_descriptor_refused():
    dbname=name('db_only');target=path('db_only')
    with psycopg.connect(bootstrap(),autocommit=True) as c:
        c.execute(sql.SQL('CREATE DATABASE {} TEMPLATE template0').format(sql.Identifier(dbname)))
    with psycopg.connect(bootstrap().rsplit('/',1)[0]+'/'+dbname,autocommit=True) as c:
        c.execute('CREATE TABLE sentinel(value text)');c.execute("INSERT INTO sentinel VALUES('keep database-only data')")
    reject_unchanged('database-only',target)
    with psycopg.connect(bootstrap().rsplit('/',1)[0]+'/'+dbname) as c:
        assert c.execute('SELECT * FROM sentinel').fetchall()==[('keep database-only data',)]
    assert not target.parent.parent.exists()

def test_running_target_refused():
    target=restore(BACKUP,name('running'))
    with socket.socket() as probe:probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
    live=Path(json.loads(ACTIVE.read_text('utf-8'))['target'])
    state=json.loads((live.parent.parent/'services.json').read_text('utf-8'))
    run=OUT/'running-probe';run.mkdir(exist_ok=False)
    cfg={'database':str(target),'frontend_dist':state['frontend_dist'],
        'runtime':{'mode':'restore-guard-isolated-no-providers','instance_id':name('running')},'port':port}
    write_json(run/'config.json',cfg)
    from demo import process_tree,stop_owned
    with (run/'server.log').open('w',encoding='utf-8') as log:
        process=subprocess.Popen([str(PYTHON),str(ROOT/'tools/p1_serve.py'),str(run/'config.json')],cwd=ROOT/'tools',stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        for _ in range(100):
            if process.poll() is not None:raise AssertionError('Isolated server exited')
            try:
                runtime=httpx.get(f'http://127.0.0.1:{port}/api/runtime',trust_env=False,timeout=1).raise_for_status().json()
                if runtime['instance_id']==name('running'):break
            except httpx.HTTPError:time.sleep(.1)
        else:raise AssertionError('Isolated server readiness failed')
        reject_unchanged('running-target',target)
        assert httpx.get(f'http://127.0.0.1:{port}/api/runtime',trust_env=False).json()==runtime
        evidence('running-instance',runtime=runtime,port=port)
    finally:
        identities=process_tree(process.pid)
        write_json(run/'services.json',{'processes':identities})
        stop_owned(run/'services.json',True)
        stop_owned(run/'services.json')
        process.wait(timeout=30)

def test_same_name_process_conflict(monkeypatch):
    entered=threading.Event();release=threading.Event();original=p1_restore._run_restore
    def delayed(*args):
        entered.set()
        assert release.wait(40)
        return original(*args)
    monkeypatch.setattr(p1_restore,'_run_restore',delayed)
    target=path('concurrent')
    with ThreadPoolExecutor(1) as pool:
        first=pool.submit(restore,BACKUP,name('concurrent'))
        try:
            assert entered.wait(30)
            before=tree(target.parent.parent)
            code="import sys;sys.path[:0]=['tools','backend'];from p1_demo import restore;restore(sys.argv[1],sys.argv[2])"
            second=subprocess.run([str(PYTHON),'-c',code,str(BACKUP),name('concurrent')],cwd=ROOT,capture_output=True,timeout=30)
            assert second.returncode!=0
            assert tree(target.parent.parent)==before
            evidence('concurrent-conflict',target=str(target),loser_exit=second.returncode,
                loser_error=second.stderr.decode('utf-8',errors='replace'),loser_changed_nothing=True)
        finally:release.set()
        assert first.result(timeout=50)==target
    reject_unchanged('concurrent-retry-refused',target)

def test_precheck_database_creation_race(monkeypatch):
    # A competing creator appears after our database existence query, before
    # CREATE DATABASE. PostgreSQL duplicate-name rejection must never adopt it.
    original=p1_restore.write_json;dbname=name('db_race');target=path('db_race')
    def write_then_race(p,value):
        original(p,value)
        if Path(p).name=='restore-state.json' and value['status']=='restoring':
            with psycopg.connect(bootstrap(),autocommit=True) as c:
                c.execute(sql.SQL('CREATE DATABASE {} TEMPLATE template0').format(sql.Identifier(dbname)))
            with psycopg.connect(bootstrap().rsplit('/',1)[0]+'/'+dbname,autocommit=True) as c:
                c.execute('CREATE TABLE race_sentinel(value text)');c.execute("INSERT INTO race_sentinel VALUES('competing creator owns this')")
    monkeypatch.setattr(p1_restore,'write_json',write_then_race)
    with pytest.raises(psycopg.errors.DuplicateDatabase):restore(BACKUP,dbname)
    with psycopg.connect(bootstrap().rsplit('/',1)[0]+'/'+dbname) as c:
        assert c.execute('SELECT * FROM race_sentinel').fetchall()==[('competing creator owns this',)]
        assert c.execute("SELECT extname FROM pg_extension WHERE extname='vector'").fetchall()==[]
    state=json.loads((target.parent.parent/'restore-state.json').read_text('utf-8'))
    assert state['status']=='failed' and not target.exists()
    evidence('database-precheck-race',state=state,competing_database_preserved=True)

def test_precheck_directory_creation_race(monkeypatch):
    target=path('dir_race');original=Path.mkdir
    def competing_mkdir(self,*args,**kwargs):
        if self==target.parent.parent:
            original(self,parents=False,exist_ok=False)
            (self/'keep-original.txt').write_bytes(b'competing filesystem owner')
        return original(self,*args,**kwargs)
    monkeypatch.setattr(Path,'mkdir',competing_mkdir)
    with pytest.raises(FileExistsError):restore(BACKUP,target.parent.parent.name)
    assert tree(target.parent.parent)=={'keep-original.txt':sha(target.parent.parent/'keep-original.txt')}
    assert not target.exists()
    with psycopg.connect(bootstrap()) as c:
        assert not c.execute('SELECT 1 FROM pg_database WHERE datname=%s',(target.parent.parent.name,)).fetchone()
    evidence('directory-precheck-race',competing_original_preserved=True,no_database_created=True)

def test_credentials_creation_race(monkeypatch):
    target=path('cred_race');credentials=RUNTIME/'.private'/(target.parent.parent.name+'.url')
    original=p1_restore.write_json
    def competing_credentials(p,value):
        original(p,value)
        if Path(p).name=='restore-state.json' and value['status']=='restoring':
            credentials.write_bytes(b'competing-credential-placeholder')
    monkeypatch.setattr(p1_restore,'write_json',competing_credentials)
    with pytest.raises(FileExistsError):restore(BACKUP,target.parent.parent.name)
    assert credentials.read_bytes()==b'competing-credential-placeholder'
    assert not target.exists()
    state=json.loads((target.parent.parent/'restore-state.json').read_text('utf-8'))
    assert state['status']=='failed'
    evidence('credential-precheck-race',state=state,competing_credentials_preserved=True)

def test_damaged_backup_refused_before_reservation():
    target=path('bad_backup');bad=OUT/'checksum-failure-backup'
    shutil.copytree(BACKUP,bad)
    (bad/'database.dump').write_bytes(b'corrupt copy, original backup untouched')
    with pytest.raises(RuntimeError,match='checksum'):restore(bad,target.parent.parent.name)
    assert not target.parent.parent.exists()
    with psycopg.connect(bootstrap()) as c:
        assert not c.execute('SELECT 1 FROM pg_database WHERE datname=%s',(target.parent.parent.name,)).fetchone()
    evidence('backup-checksum',no_target_created=True,source_backup_untouched=True)

@pytest.mark.parametrize('stage',['pg_restore','verification','original-copy','ledger'])
def test_failed_restore_quarantined(monkeypatch,stage):
    target=path('fail_'+stage.replace('-','_'))
    original_copy=shutil.copytree
    def fail_restore(folder,dbname,password):
        # Actual pg_restore receives a corrupt archive; no mock SQL success.
        bad=OUT/'bad-archive';bad.mkdir(exist_ok=True)
        (bad/'database.dump').write_bytes(b'not a pg_dump archive')
        return original_run(bad,dbname,password)
    def fail_verification(*args):raise RuntimeError('MOCK injected verification failure after real pg_restore')
    def fail_copy(source,destination,**kwargs):
        original_copy(source,destination,**kwargs)
        raise OSError('MOCK injected failure after copying new target originals')
    original_run=p1_restore._run_restore
    with monkeypatch.context() as m:
        if stage=='pg_restore':m.setattr(p1_restore,'_run_restore',fail_restore)
        elif stage=='verification':m.setattr(p1_restore,'_verify_archive',fail_verification)
        elif stage=='original-copy':m.setattr(p1_restore.shutil,'copytree',fail_copy)
        else:m.setattr(RagBudget,'snapshot',lambda self: {'MOCK':'ledger mismatch'})
        with pytest.raises((RuntimeError,OSError)):restore(BACKUP,target.parent.parent.name)
    state=json.loads((target.parent.parent/'restore-state.json').read_text('utf-8'))
    assert state['status']=='failed' and not target.exists()
    before=tree(target.parent.parent)
    with pytest.raises(RuntimeError):restore(BACKUP,target.parent.parent.name)
    with pytest.raises(RuntimeError):create_target(target.parent.parent.name)
    with pytest.raises(RuntimeError):assert_target_ready(target)
    with pytest.raises(RuntimeError):start(target,0)
    import p1_demo
    with monkeypatch.context() as m:
        m.setattr(sys,'argv',['p1_demo.py','cutover','--target',str(target)])
        with pytest.raises(RuntimeError,match='incomplete/failed'):p1_demo.main()
    # Even the private verification descriptor cannot bypass candidate gating.
    with pytest.raises(RuntimeError):assert_target_ready(target.parent/'.restore.pg.json')
    assert tree(target.parent.parent)==before
    evidence('failure-'+stage,state=state,retry_refused=True,launch_refused=True,files_preserved=True)

def test_fresh_restore_complete_and_all_equal():
    target=restore(BACKUP,name('success'))
    # Independent full table canonical hashes against the retained live baseline,
    # in addition to the implementation's archive COPY/sequence checks.
    baseline=json.loads((OUT/'before.json').read_text('utf-8'))
    manifest=target_manifest(target)
    assert manifest==baseline['manifest']
    assert RagBudget(target,RUN).snapshot()==baseline['budget']
    assert_target_ready(target)
    verification=json.loads((target.parent.parent/'restore-verification.json').read_text('utf-8'))
    assert verification['all_equal'] and len(verification['tables'])==24
    assert len(verification['sequences'])==8 and len(verification['originals'])==5
    state=target.parent.parent/'restore-state.json'
    saved=state.with_name('restore-state.saved.json')
    state.rename(saved)
    try:
        with pytest.raises(RuntimeError,match='completion state missing'):assert_target_ready(target)
    finally:saved.rename(state)
    evidence('success',target=str(target),all_tables_originals_ledger_equal=True,manifest=manifest,verification=verification)

def test_older_restore_point_cannot_replace_new_writes(monkeypatch):
    # Real isolated selected target has a post-backup document. Invoke the actual
    # cutover CLI against a private selector; never rewrite the live selector.
    current=restore(BACKUP,name('current'));older=restore(BACKUP,name('older'))
    sentinel(current,'NEWER_THAN_RECOVERY_POINT')
    local_active=OUT/'isolated-active.json'
    write_json(local_active,{'target':str(current),'url':'http://127.0.0.1:0','sqlite_writes_disabled':True})
    import p1_demo
    monkeypatch.setattr(p1_demo,'ACTIVE',local_active)
    before=snapshot(current);older_before=snapshot(older);selector=local_active.read_bytes()
    monkeypatch.setattr(sys,'argv',['p1_demo.py','cutover','--target',str(older)])
    with pytest.raises(RuntimeError,match='Recovery target differs'):p1_demo.main()
    assert local_active.read_bytes()==selector
    # The launcher legitimately creates lock files. All table/sequence/original
    # data and every file that existed before the attempt must remain identical.
    after=snapshot(current);old_after=snapshot(older)
    for original,final in ((before,after),(older_before,old_after)):
        assert original['data']==final['data'] and original['sequences']==final['sequences']
        assert all(final['files'].get(k)==v for k,v in original['files'].items())
    evidence('stale-cutover',current=str(current),candidate=str(older),new_write_preserved=True,selector_unchanged=True)

@pytest.mark.parametrize('invalid',['bjut_p1_'+'a'*56,'postgres','bjut_p1_bad-name'])
def test_invalid_names_refused(invalid):
    with pytest.raises(ValueError):restore(BACKUP,invalid)
