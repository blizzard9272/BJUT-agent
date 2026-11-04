"""R1/R2 and scheduler repair gates on newly created synthetic PostgreSQL targets."""
import ast
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest
from persistence.postgres_store import engine_for, configuration
from persistence.rag_budget import RagBudget, POLICY
from persistence import storage
from source_migration_repair_support import PROJECT, EVIDENCE, PORT, ROLE, RUN, owned_root, new_target, write


def function_from_source(path, name, namespace):
    """Execute the exact affected test body without importing legacy live-target globals."""
    source = Path(path).read_text('utf-8')
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name==name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), namespace)
    return namespace[name]


def test_repaired_imports_return_submodules_without_database():
    for path, module, aliases in [
        (PROJECT/'backend/tests/test_p31_domains.py', 'persistence.storage', {'storage_connect'}),
        (PROJECT/'backend/tests/test_p1_restore.py', 'persistence.rag_budget', {'POLICY'}),
    ]:
        tree = ast.parse(path.read_text('utf-8'))
        node = next(n for n in tree.body if isinstance(n,ast.ImportFrom) and n.module==module
                    and aliases <= {alias.asname or alias.name for alias in n.names})
        scope = {}
        exec(compile(ast.Module(body=[node],type_ignores=[]),str(path),'exec'),scope)
        if 'storage_connect' in aliases:
            assert scope['storage_connect'] is storage.connect
        else:
            assert scope['POLICY'] is POLICY


def test_no_unsafe_dotted_builtin_import_in_maintained_source():
    roots = [PROJECT/'backend/src', PROJECT/'backend/tests', PROJECT/'tools', PROJECT/'work/P3_Intranet/Personal/app']
    findings = []
    for root in roots:
        paths = list(root.rglob('*.py')) if root.name=='src' else list(root.glob('*.py'))
        for path in paths:
            tree = ast.parse(path.read_text('utf-8-sig'))
            for node in ast.walk(tree):
                if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=='__import__' and node.args and isinstance(node.args[0],ast.Constant):
                    value = node.args[0].value
                    if not isinstance(value,str) or '.' not in value:
                        continue
                    fromlist = next((key.value for key in node.keywords if key.arg=='fromlist'),node.args[3] if len(node.args)>3 else None)
                    if fromlist is None or isinstance(fromlist,(ast.List,ast.Tuple)) and not fromlist.elts:
                        findings.append((str(path),node.lineno,value))
    assert not findings, findings


@pytest.fixture
def root():
    if not os.environ.get('BJUT_REPAIR_ROOT'):
        pytest.skip('Requires the explicitly created source-migration repair cluster')
    return owned_root()


def table_snapshot(target):
    from p1_database import target_manifest
    cfg = configuration(target)
    assert cfg['database'].startswith('bjut_p1_repair_') and f':{PORT}/' in cfg['url']
    files = {str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in target.parent.parent.rglob('*') if p.is_file()}
    files[cfg['credentials_file']] = hashlib.sha256(Path(cfg['credentials_file']).read_bytes()).hexdigest()
    with engine_for(str(target)).connect() as c:
        sequences = {name:list(c.exec_driver_sql(f'SELECT last_value,is_called FROM "{name}"').one())
            for name in c.exec_driver_sql("SELECT sequencename FROM pg_sequences WHERE schemaname='public'").scalars().all()}
    return {'tables':target_manifest(target), 'sequences':sequences, 'files':files}


def valid_synthetic_backup(target, folder):
    cfg = configuration(target)
    assert cfg['database'].startswith('bjut_p1_repair_')
    folder.mkdir()
    (folder/'uploads').mkdir()
    binary = PROJECT/'work/P1_PostgreSQL/runtime/postgres/bin/pg_dump.exe'
    result = subprocess.run([str(binary),'-h','127.0.0.1','-p',str(PORT),'-U',ROLE,'-d',cfg['database'],
        '-Fc','-f',str(folder/'database.dump')],capture_output=True,timeout=60)
    assert result.returncode==0, 'synthetic_backup_failed'
    write(folder/'manifest.json',{'files':{'database.dump':hashlib.sha256((folder/'database.dump').read_bytes()).hexdigest()}})


def test_exact_repaired_ledger_only_case_refuses_overwrite(root, monkeypatch):
    import p1_restore
    targets = []
    def empty(kind):
        target = new_target(root, kind, 'p2_0002')
        (target.parent/'uploads').mkdir()
        targets.append(target)
        return target
    def forbidden(*args, **kw):
        pytest.fail('Existing target guard must reject before administration/restore')
    monkeypatch.setattr(p1_restore,'RUNTIME',root/'restore-runtime')
    monkeypatch.setattr(p1_restore,'bootstrap',forbidden)
    monkeypatch.setattr(p1_restore,'_run_restore',forbidden)
    def reject_unchanged(kind,target):
        folder = root/('backup-ledger-'+uuid4().hex[:6])
        valid_synthetic_backup(target,folder)
        before = table_snapshot(target)
        with pytest.raises(RuntimeError,match='new unused target'):
            p1_restore.restore_new(folder,target.parent.parent.name,home=root)
        after = table_snapshot(target)
        assert before==after
        write(EVIDENCE/'case-reports'/target.parent.parent.name/'ledger-only-refusal.json',{'case':kind,'unchanged':True,'before':before,'after':after,
            'body_source':'test_p1_restore.py::test_ledger_only_refused (AST extracted, unchanged body)',
            'legacy_module_globals_not_loaded':True,'administration_called':False})
    original = PROJECT/'backend/tests/test_p1_restore.py'
    scope = {'empty':empty,'engine_for':engine_for,'json':json,'POLICY':POLICY,'RUN':RUN,'RagBudget':RagBudget,'reject_unchanged':reject_unchanged}
    function_from_source(original,'test_ledger_only_refused',scope)()
    assert len(targets)==1


def test_existing_original_directory_and_database_only_rejected(root,monkeypatch):
    import psycopg
    from psycopg import sql
    import p1_restore
    seed = new_target(root,'restore_seed','p2_0002')
    folder = root/('backup-reject-'+uuid4().hex[:6])
    valid_synthetic_backup(seed,folder)
    monkeypatch.setattr(p1_restore,'RUNTIME',root/'restore-runtime')
    monkeypatch.setattr(p1_restore,'_run_restore',lambda *a,**k:pytest.fail('Must not restore existing targets'))
    for original in [False,True]:
        name = 'bjut_p1_repair_existing_'+uuid4().hex[:8]
        target = root/'targets'/name
        target.mkdir()
        if original:
            (target/'sentinel.txt').write_bytes(b'Synthetic original must remain')
        before = {p.name:p.read_bytes() for p in target.iterdir() if p.is_file()}
        with pytest.raises(RuntimeError,match='new unused target'):
            p1_restore.restore_new(folder,name,home=root)
        assert before=={p.name:p.read_bytes() for p in target.iterdir() if p.is_file()}
    name = 'bjut_p1_repair_db_only_'+uuid4().hex[:8]
    with psycopg.connect(host='127.0.0.1',port=PORT,user=ROLE,dbname='postgres',autocommit=True) as c:
        c.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    with psycopg.connect(host='127.0.0.1',port=PORT,user=ROLE,dbname=name,autocommit=True) as c:
        c.execute('CREATE TABLE sentinel(value text)')
        c.execute("INSERT INTO sentinel VALUES('synthetic keep')")
    monkeypatch.setattr(p1_restore,'bootstrap',lambda:f'postgresql://{ROLE}@127.0.0.1:{PORT}/postgres')
    with pytest.raises(RuntimeError,match='new unused database'):
        p1_restore.restore_new(folder,name,home=root)
    assert not (root/'targets'/name).exists()
    with psycopg.connect(host='127.0.0.1',port=PORT,user=ROLE,dbname=name) as c:
        assert c.execute('SELECT * FROM sentinel').fetchall()==[('synthetic keep',)]


def personal_service(root,monkeypatch,label):
    from ingestion.p33_service import PersonalService
    from persistence import portal_store
    from source_migration_repair_support import add_run
    target = new_target(root,label,'p3_0004')
    with engine_for(str(target)).begin() as c:
        c.exec_driver_sql('ALTER TABLE p3_space DROP CONSTRAINT p3_space_data_domain_check')
        c.exec_driver_sql("ALTER TABLE p3_space ADD CONSTRAINT p3_space_data_domain_check CHECK(data_domain IN ('public','internal_simulated','internal_personal'))")
        c.exec_driver_sql("INSERT INTO p3_space(singleton,space_id,data_domain,external_allowed) VALUES(1,%s,'internal_personal',false)",(uuid4().hex,))
    add_run(target)
    portal_store.init_schema(target)
    monkeypatch.setenv('BJUT_RUNTIME_ROOT',str(root))
    monkeypatch.setenv('BJUT_EMBEDDING_ENABLED','false')
    home = root/'personal-states'/target.parent.parent.name
    assert not home.exists(), 'Each new database must have its own fresh runtime state'
    service = PersonalService(home,target)
    monkeypatch.setattr(service.runtime,'start',lambda:pytest.fail('Real collector must not start'))
    settings = portal_store.get_settings(target)
    settings.update(enabled=True,interval_minutes=1)
    portal_store.save_settings(target,settings)
    return service,portal_store


class OneTick:
    def __init__(self): self.calls=0
    def wait(self,seconds):
        self.calls+=1
        return self.calls>1
    def set(self): pass


def wait_idle(service):
    deadline=time.monotonic()+30
    while service.active_run() and time.monotonic()<deadline: time.sleep(.02)
    assert service.active_run() is None


def test_old_flag_only_fixture_has_no_journal_and_is_rejected(root,monkeypatch):
    service,store=personal_service(root,monkeypatch,'old_flag')
    store.set_sync_campaign(service.target,initial_from='2026-10-14',initial_to='2026-10-20',initial_complete=True)
    normal=service.normal_sync_state()
    assert not normal['incremental_ready'] and normal['baseline'] is None
    seen=[]
    original=service.start_time_sync
    def record(kind,*a,**kw):
        try:return original(kind,*a,**kw)
        except ValueError as error:
            seen.append((kind,str(error)))
            raise
    monkeypatch.setattr(service,'start_time_sync',record)
    service._scheduler_stop=OneTick()
    try:
        service._schedule_loop()
        assert seen==[('initial','initial_sync_already_complete')]
        assert store.latest_run(service.target) is None
        write(EVIDENCE/'case-reports'/service.target.parent.parent.name/'scheduler-old-fixture-analysis.json',{'normal_state':normal,'observed_rejection':seen,
            'reason':'DB completion flag without journal baseline is inconsistent with the current scheduler contract'})
    finally: service.assets.close()


def test_normal_initial_and_incremental_scheduler_with_real_pg(root,monkeypatch):
    from ingestion.p33_service import TZ
    service,store=personal_service(root,monkeypatch,'normal_scheduler')
    today=datetime.now(TZ).date().isoformat()
    class Portal:
        def __init__(self):self.calls=[]
        def call(self,action,payload=None,**kw):
            if action=='status':return {'connected':True}
            assert action=='capture'
            self.calls.append(payload)
            category=payload['categories'][0]
            notices=[]
            if category=='校发通知':
                notices=[{'title':'合成正常调度通知','body':'仅用于隔离调度技术验收，不是学校实际政策。合成活动领取地点为合成楼208室，材料费42元。'*3,
                    'url':'https://my.bjut.edu.cn/synthetic-repair-scheduler','category':category,
                    'list_published_at':today,'latest_published_at':today,'in_scope':True,'attachments':[]}]
            return {'categories':[{'category':category,'pages':1,'item_count':len(notices),'complete':True,'reason':None}],
                'listed_count':len(notices),'notices':notices,'failures':[],'request_count':1,'complete':True}
    portal=Portal()
    service.client=service.runtime.client=portal
    from security import portal_security
    monkeypatch.setattr(portal_security,'allowed_hosts',lambda _: {'my.bjut.edu.cn'})
    rounds=[]
    try:
        for mode in ['time_initial','time_incremental']:
            service._scheduler_stop=OneTick()
            service._schedule_loop()
            wait_idle(service)
            row=store.latest_run(service.target)
            assert row['mode']==mode and row['status']=='complete',row
            assert row['coverage']['complete']
            state=service.normal_sync_state()
            assert state['incremental_ready'] and state['successful_watermark']==today
            rounds.append({'mode':mode,'run_id':row['id'],'status':row['status'],'normal_state':state,'summary':row['coverage']})
            if mode=='time_initial':
                with closing(store.connect(service.target)) as c,c:
                    c.execute('UPDATE p33_sync_runs SET ended_at=? WHERE id=?',
                        ((datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat(),row['id']))
        assert rounds[0]['run_id']!=rounds[1]['run_id']
        assert rounds[0]['summary']['added']==1 and rounds[1]['summary']['unchanged']==1
        assert len(portal.calls)==16
        write(EVIDENCE/'case-reports'/service.target.parent.parent.name/'normal-scheduler.json',{'rounds':rounds,'synthetic_collector_calls':len(portal.calls),
            'real_collection':0,'model_calls':0,'index':'real isolated keyword index'})
    finally:
        wait_idle(service)
        service.assets.close()
