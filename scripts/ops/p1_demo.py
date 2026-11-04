"""Single-origin PostgreSQL RAG lifecycle and coherent backup/restore."""
import argparse,json,os,shutil,socket,subprocess,sys,time
from pathlib import Path
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'scripts/ops')]
from demo import exclusive,alive,stop_owned,process_tree,source_hash,tree_hash,powershell
from p1_database import HOME,RUNTIME,configuration,runtime_database,create_target,write_json,sha,assert_target_ready
from persistence.rag_budget import RagBudget
from rag_demo import RUN_ID,prepare_index
PYTHON=Path(sys.executable)
ACTIVE=HOME/'active-target.json'

def state_path(target):return target.parent.parent/'services.json'
def clean_environment(target):
    env=dict(os.environ)
    for key in ('DASHSCOPE_API_KEY','BJUT_EMBEDDING_API_KEY','FIRECRAWL_API_KEY','BJUT_MODEL','BJUT_MODEL_BASE_URL','BJUT_MODEL_REGION','BJUT_EMBEDDING_MODEL','BJUT_EMBEDDING_DIMENSIONS','BJUT_EMBEDDING_REGION','BJUT_EMBEDDING_BASE_URL','BJUT_M62_PROVIDER_AUTHORIZED','BJUT_M62_BUDGET_DB','BJUT_M62_RUN_ID'):
        env.pop(key,None)
    env.update(PYTHONIOENCODING='utf-8',BJUT_PROVIDER_CALLS_ALLOWED='true',BJUT_EMBEDDING_ENABLED='true',BJUT_EMBEDDING_MODEL='text-embedding-v4',BJUT_EMBEDDING_DIMENSIONS='1024',BJUT_EMBEDDING_REGION='cn-beijing',BJUT_RAG_BUDGET_DB=str(target),BJUT_RAG_RUN_ID=RUN_ID,BJUT_M62_REAL_MODE='false')
    env.update(LANGSMITH_TRACING='false',LANGCHAIN_TRACING_V2='false',LANGCHAIN_TRACING='false')
    return env
def pgctl(*args):
    # On Windows a postmaster can retain pg_ctl's inherited pipe handles after
    # pg_ctl exits. File-backed output avoids waiting for EOF from the server.
    with (RUNTIME/'pg_ctl.log').open('ab') as log:
        result=subprocess.run([str(RUNTIME/'postgres/bin/pg_ctl.exe'),'-D',str(RUNTIME/'cluster'),*args],stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW,timeout=90)
    if result.returncode:raise RuntimeError('Owned PostgreSQL operation failed; inspect runtime/pg_ctl.log')
    return result
def ensure_database():
    # pg_ctl checks postmaster PID against this data directory; no system service.
    status=subprocess.run([str(RUNTIME/'postgres/bin/pg_ctl.exe'),'-D',str(RUNTIME/'cluster'),'status'],capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
    if status.returncode:
        with socket.socket() as s:
            try:s.bind(('127.0.0.1',55432))
            except OSError:raise RuntimeError('Database port occupied; refusing to adopt another server') from None
        pgctl('-l',str(RUNTIME/'postgres.log'),'-o','-h 127.0.0.1 -p 55432','-w','start')
    # The live server must report exactly this cluster before any lifecycle work.
    from p1_database import bootstrap
    import psycopg
    with psycopg.connect(bootstrap(),autocommit=True) as c:
        actual=c.execute('SHOW data_directory').fetchone()[0]
        if Path(actual).resolve()!= (RUNTIME/'cluster').resolve():raise RuntimeError('Database cluster identity mismatch')

def owned_application_alive(state):
    """Historical PID reuse or a surviving console host is not a live PG app.

    Never stops anything. Ambiguous identities fail closed, and a matching
    Python launcher/interpreter blocks shutdown even before its HTTP is ready.
    """
    expected=[r for r in state.get('processes',[]) if 'p1_serve.py' in (r.get('CommandLine') or '')]
    if not expected:return False
    filters=' OR '.join('ProcessId = '+str(int(r['ProcessId'])) for r in expected)
    rows=powershell("[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); "
        + "ConvertTo-Json -InputObject @(Get-CimInstance Win32_Process -Filter '"+filters+"' | "
        + "Select-Object ProcessId,@{n='CreatedTicks';e={$_.CreationDate.ToUniversalTime().Ticks.ToString()}},CommandLine,ExecutablePath)")
    if not isinstance(rows,list):rows=[rows]
    for actual in rows:
        prior=next((r for r in expected if r['ProcessId']==actual['ProcessId']),None)
        if prior and str(prior['CreatedTicks'])==str(actual['CreatedTicks']):
            # A creation match blocks even if the remaining inspection is
            # ambiguous. A different creation time proves this is a reused PID.
            return True
    return False
def verify(state):
    import httpx
    if not alive(state['processes']):raise RuntimeError('Application is stopped')
    stop_owned(Path(state['identity_file']),True)
    info=httpx.get(state['url']+'/api/runtime',trust_env=False,timeout=10).raise_for_status().json()
    if info['instance_id']!=state['runtime']['instance_id'] or info['storage']['database']!=state['database_name']:
        raise RuntimeError('Application or database identity mismatch')
    if state['runtime']['source_sha256']!=source_hash() or state['runtime']['build_sha256']!=tree_hash(Path(state['frontend_dist'])):
        raise RuntimeError('Source/build changed; stop and rebuild')
    return info
def stop(target):
    identity=state_path(target)
    if identity.exists():
        state=json.loads(identity.read_text('utf-8'))
        if alive(state['processes']):
            # Verify application instance as well as OS identities before stopping.
            import httpx
            info=httpx.get(state['url']+'/api/runtime',trust_env=False,timeout=10).raise_for_status().json()
            if (info['instance_id']!=state['runtime']['instance_id'] or info['build_sha256']!=state['runtime']['build_sha256']
                or info['storage']['database']!=state['database_name']):raise RuntimeError('Unexpected application instance/build/database')
            stop_owned(identity)
        if alive(state['processes']):raise RuntimeError('Application processes did not stop')
def start(target,port):
    assert_target_ready(target)
    ensure_database()
    from agent.rag_state import assert_ready
    assert_ready(target)
    identity=state_path(target)
    if identity.exists():
        state=json.loads(identity.read_text('utf-8'))
        if alive(state['processes']):verify(state);print(state['url']);return
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        try:s.bind(('127.0.0.1',port))
        except OSError:raise RuntimeError('Application port occupied; existing process retained') from None
    if port in (8001,8088,8091,5173):raise RuntimeError('Reserved application port')
    env=clean_environment(target)
    os.environ.update({k:v for k,v in env.items() if k.startswith('BJUT_')})
    budget=RagBudget(target,RUN_ID);before=budget.snapshot()
    from security.data_domains import local_only
    if local_only(target):
        from retrieval.search import load_snapshot
        state,documents,rows,_=load_snapshot(target)
        audit={'status':'reused','documents':len(documents),'chunks':len(rows),
               'embedding_requests':0,'retrieval_mode':'bm25','embedding_status':'space_egress_denied'}
    else:
        audit=prepare_index(target,budget,reuse_only=True)
    after=budget.snapshot()
    if before!=after or audit['embedding_requests']!=0:
        raise RuntimeError('Normal P1 startup must reuse imported vectors without provider requests')
    run=target.parent.parent/'runs'/uuid4().hex;run.mkdir(parents=True)
    with (run/'build.log').open('w',encoding='utf-8') as log:
        result=subprocess.run(['cmd.exe','/d','/c','npm','run','build'],cwd=ROOT/'frontend',env=env,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:raise RuntimeError('Frontend build failed; inspect '+str(run/'build.log'))
    shutil.copytree(ROOT/'frontend/dist',run/'dist')
    runtime={'mode':'rag-real-postgresql','instance_id':run.name,'source_sha256':source_hash(),'build_sha256':tree_hash(run/'dist'),
        'provider_calls_allowed':True,'budget_limits_enforced':False,'budget_usage_recorded':True,'run_id':RUN_ID,
        'embedding_model':'text-embedding-v4','embedding_dimensions':1024,'index_startup':audit}
    if local_only(target):
        runtime.update(mode='internal-simulated',provider_calls_allowed=False,
                       embedding_model=None,embedding_dimensions=None)
        from integrations.local_model import route, verify_model
        local=route(target)
        if local:
            verify_model(local)
            runtime.update(mode='internal-simulated-ollama',local_model_only=True,
                           local_model=local['model'],local_model_digest=local['digest'],
                           local_model_endpoint=local['endpoint'],external_sends_allowed=False)
    cfg={'database':str(target),'frontend_dist':str(run/'dist'),'runtime':runtime,'port':port}
    write_json(run/'config.json',cfg)
    with (run/'server.log').open('w',encoding='utf-8') as log:
        proc=subprocess.Popen([str(PYTHON),str(ROOT/'scripts/ops/p1_serve.py'),str(run/'config.json')],cwd=ROOT/'backend',env=env,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
    state={'url':f'http://127.0.0.1:{port}','database':str(target),'database_name':configuration(target)['database'],
        'frontend_dist':str(run/'dist'),'runtime':runtime,'run':str(run),'identity_file':str(identity),'processes':process_tree(proc.pid)}
    write_json(identity,state)
    import httpx
    try:
        for _ in range(150):
            if proc.poll() is not None:raise RuntimeError('Application exited; inspect '+str(run/'server.log'))
            try:
                info=httpx.get(state['url']+'/api/runtime',trust_env=False,timeout=2).raise_for_status().json()
                if info['instance_id']==run.name:break
            except httpx.HTTPError:time.sleep(.2)
        else:raise RuntimeError('Application readiness timed out')
        state['processes']=process_tree(proc.pid);write_json(identity,state);verify(state)
        write_json(run/'startup-audit.json',{'before':before,'after':after,'index':audit,'storage':info['storage']})
        print(state['url'],flush=True)
    except BaseException:
        if proc.poll() is None:
            state['processes']=process_tree(proc.pid);write_json(identity,state);stop_owned(identity)
        raise

def backup(target):
    ensure_database()
    with exclusive(target.parent/'.in-use.lock'):
        name=configuration(target)['database']
        folder=HOME/'backups'/(time.strftime('%Y%m%dT%H%M%S')+'-'+uuid4().hex[:8]);folder.mkdir(parents=True)
        from sqlalchemy.engine import make_url
        url=make_url(configuration(target)['url']);env=dict(os.environ,PGPASSWORD=url.password)
        args=[str(RUNTIME/'postgres/bin/pg_dump.exe'),'-h','127.0.0.1','-p','55432','-U',url.username,'-d',name,'-Fc','--no-owner','--no-acl','-f',str(folder/'database.dump')]
        r=subprocess.run(args,env=env,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
        if r.returncode:raise RuntimeError('pg_dump failed')
        shutil.copytree(target.parent/'uploads',folder/'uploads')
        files={p.relative_to(folder).as_posix():sha(p) for p in folder.rglob('*') if p.is_file()}
        write_json(folder/'manifest.json',{'database':name,'files':files,'runtime':runtime_database(target),'budget':RagBudget(target,RUN_ID).snapshot(),'created_at':time.time()})
        return folder
def restore(folder,name):
    ensure_database()
    from p1_restore import restore_new
    return restore_new(folder,name)
def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['start','stop','status','budget','db-stop','backup','restore','cutover']);p.add_argument('--target',type=Path);p.add_argument('--port',type=int,default=8092);p.add_argument('--backup',type=Path);p.add_argument('--name',default='bjut_p1_restore');a=p.parse_args()
    target=(a.target or (Path(json.loads(ACTIVE.read_text('utf-8'))['target']) if ACTIVE.exists() else HOME/'targets/bjut_p1_isolated/data/bjut.pg.json')).resolve()
    with exclusive(HOME/'.launcher.lock'):
        if a.action=='start':start(target,a.port)
        elif a.action=='stop':stop(target);print('P1 application stopped; database and data retained.')
        elif a.action=='status':print(json.dumps(verify(json.loads(state_path(target).read_text('utf-8'))),ensure_ascii=False,indent=2))
        elif a.action=='budget':print(json.dumps(RagBudget(target,RUN_ID).snapshot(),ensure_ascii=False,indent=2))
        elif a.action=='backup':print(backup(target))
        elif a.action=='restore':print(restore(a.backup,a.name))
        elif a.action=='db-stop':
            for identity in (HOME/'targets').glob('*/services.json'):
                s=json.loads(identity.read_text('utf-8'))
                if owned_application_alive(s):raise RuntimeError('Stop all owned P1 applications before database shutdown')
            ensure_database();pgctl('-m','fast','-w','stop');print('Owned P1 PostgreSQL cluster stopped.')
        elif a.action=='cutover':
            if not a.target:raise RuntimeError('Explicit validated target required')
            assert_target_ready(target)
            ensure_database()
            from p1_database import sha
            source=ROOT/'work/RAG_今晚/demo/data'
            frozen=Path(json.loads((HOME/'frozen-source.json').read_text('utf-8'))['path'])
            import sqlite3
            from p1_database import canonical
            # Source has been stopped since freeze. Refuse any unhandled late writes.
            for file in ['bjut.sqlite3','budget.sqlite3']:
                with sqlite3.connect(source/file) as old,sqlite3.connect(frozen/file) as snap:
                    for (table,) in snap.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
                        if canonical(old.execute(f'SELECT * FROM {table}'))!=canonical(snap.execute(f'SELECT * FROM {table}')):raise RuntimeError('Source changed since freeze; delta migration required')
            expected=json.loads((frozen/'manifest.json').read_text('utf-8'))['files']
            old_files={str(p.relative_to(source)):sha(p) for p in (source/'uploads').iterdir() if p.is_file()}
            if old_files!=expected:raise RuntimeError('Source originals changed since freeze; delta migration required')
            from persistence.postgres_store import assert_schema
            assert_schema(target)
            if RagBudget(target,RUN_ID).snapshot()['limits_enforced']:raise RuntimeError('Budget policy changed')
            if ACTIVE.exists():
                current=Path(json.loads(ACTIVE.read_text('utf-8'))['target']).resolve()
                if current!=target:
                    # Changing to an older PostgreSQL restore can also lose new
                    # writes. Require a stopped, complete copy of current state.
                    from p1_database import target_manifest
                    with exclusive(current.parent/'.in-use.lock'),exclusive(target.parent/'.in-use.lock'):
                        if target_manifest(current)!=target_manifest(target):
                            raise RuntimeError('Recovery target differs from current data/ledger/originals; cutover refused. Back up and reconcile post-cutover writes first.')
            write_json(ACTIVE,{'target':str(target.resolve()),'url':f'http://127.0.0.1:{a.port}','sqlite_writes_disabled':True})
            write_json(source.parent/'postgres-cutover.json',{'target':str(target.resolve()),'active_file':str(ACTIVE),'old_source_frozen':True})
            print('PostgreSQL target selected; start the unified RAG command.')
if __name__=='__main__':main()
