"""Complete personal backup bundle, including independent attachment originals.

Source must be idle for a consistent asset manifest. Restore creates a new target
only, leaves a failed restore intact, and publishes the descriptor after raw-file
and database checks. Existing public restore validation is retained.
"""
from pathlib import Path
import sys,json,os,hashlib,shutil,subprocess,time
ROOT=Path(__file__).resolve().parents[2];HOME=Path(os.environ['BJUT_RUNTIME_ROOT']) if os.environ.get('BJUT_RUNTIME_ROOT') else ROOT/'var/unconfigured-personal'
sys.path.insert(0,str(Path(__file__).resolve().parent))
from persistence.postgres_store import configuration, engine_for, runtime_database
from security.data_domains import policy
from persistence.rag_budget import RagBudget
from persistence import asset_store

def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def write(path,value):path.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str)+'\n',encoding='utf-8')
def inventory(folder):
    result={}
    for path in folder.rglob('*'):
        if path.is_symlink():raise RuntimeError('asset_backup_symlink_refused')
        if path.is_file():result[path.relative_to(folder).as_posix()]=sha(path)
    return result

def metadata(target):
    if not asset_store.available(target):return {}
    with engine_for(str(target)).connect() as c:
        if c.exec_driver_sql("SELECT count(*) FROM p33_asset_jobs WHERE status IN ('queued','running','indexing')").scalar():
            raise RuntimeError('asset_backup_requires_idle_jobs')
        return {name:hashlib.sha256(json.dumps([dict(row) for row in c.exec_driver_sql(f'SELECT * FROM {name} ORDER BY 1').mappings()],sort_keys=True,default=str).encode()).hexdigest()
                for name in ['p33_asset_schema','p33_assets','p33_asset_versions','p33_asset_jobs']}

def require_personal(target):
    scope=policy(target) or {}
    if scope.get('data_domain')!='internal_personal' or scope.get('external_allowed'):raise RuntimeError('asset_personal_scope_required')

def backup(target,destination):
    from sqlalchemy.engine import make_url
    import p1_demo
    from p1_database import PG_BIN
    target=Path(target).resolve();destination=Path(destination).resolve();require_personal(target)
    before=metadata(target);raw_root=asset_store.root(target);raw_before=inventory(raw_root) if raw_root.exists() else {}
    destination.mkdir(parents=True,exist_ok=False);core=destination/'database';core.mkdir()
    cfg=configuration(target);url=make_url(cfg['url'])
    result=subprocess.run([str(PG_BIN/'pg_dump.exe'),'-h','127.0.0.1','-p',str(url.port or 5432),'-U',url.username,'-d',url.database,'-Fc','--no-owner','--no-acl','-f',str(core/'database.dump')],env=dict(os.environ,PGPASSWORD=url.password or ''),capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:raise RuntimeError('asset_backup_dump_failed')
    uploads=target.parent/'uploads'
    if uploads.exists():shutil.copytree(uploads,core/'uploads')
    else:(core/'uploads').mkdir()
    with engine_for(str(target)).connect() as c:run_id=c.exec_driver_sql('SELECT run_id FROM rag_run WHERE singleton=1').scalar_one()
    write(core/'manifest.json',{'database':cfg['database'],'files':inventory(core),'runtime':runtime_database(target),'budget':RagBudget(target,run_id).snapshot(),'created_at':time.time()})
    if raw_root.exists():shutil.copytree(raw_root,destination/'assets')
    else:(destination/'assets').mkdir()
    if metadata(target)!=before or (inventory(raw_root) if raw_root.exists() else {})!=raw_before or inventory(destination/'assets')!=raw_before:
        raise RuntimeError('asset_backup_source_changed')
    write(destination/'bundle.json',{'version':1,'created_at':time.time(),'asset_metadata':before,'files':inventory(destination)})
    return destination

def checked_bundle(bundle):
    bundle=Path(bundle).resolve();value=json.loads((bundle/'bundle.json').read_text('utf-8'))
    actual=inventory(bundle);actual.pop('bundle.json',None)
    if value.get('version')!=1 or actual!=value['files']:raise RuntimeError('asset_backup_bundle_changed')
    return value

def restore(bundle,name,destination_home):
    import rag_demo,p1_demo
    from p1_restore import restore_new
    bundle=Path(bundle).resolve();manifest=checked_bundle(bundle)
    core=json.loads((bundle/'database/manifest.json').read_text('utf-8'))
    run_id=core['budget']['run_id']
    if not run_id.startswith('P33-'):raise RuntimeError('asset_personal_scope_required')
    destination_home=Path(destination_home).resolve();(destination_home/'targets').mkdir(parents=True,exist_ok=True)
    # Existing personal restoration uses the same run-id binding; preserve ledger checks.
    previous=(rag_demo.RUN_ID,p1_demo.RUN_ID);rag_demo.RUN_ID=p1_demo.RUN_ID=run_id
    target=None
    try:
        target=restore_new(bundle/'database',name,home=destination_home)
        pending=target.with_name('.asset-restore.pg.json')
        target.replace(pending)  # Hide the candidate until assets are independently verified.
        shutil.copytree(bundle/'assets',pending.parent/'assets')
        require_personal(pending)
        if metadata(pending)!=manifest['asset_metadata'] or checked_bundle(bundle)!=manifest:
            raise RuntimeError('asset_restore_metadata_changed')
        if inventory(pending.parent/'assets')!=inventory(bundle/'assets'):raise RuntimeError('asset_restore_originals_changed')
        descriptor=json.loads(pending.read_text('utf-8'));scope=policy(pending)
        descriptor.update(local_model_only=True,data_domain='internal_personal',space_id=scope['space_id'])
        write(pending,descriptor)
        pending.replace(target)
        write(target.parent.parent/'asset-restore-verification.json',{'complete':True,'metadata_equal':True,'originals_equal':True,'source_bundle':str(bundle)})
        return target
    except BaseException:
        if target is not None:
            state_path=target.parent.parent/'restore-state.json';state=json.loads(state_path.read_text('utf-8'));state['status']='failed';state['asset_verification']='failed';write(state_path,state)
        raise
    finally:rag_demo.RUN_ID,p1_demo.RUN_ID=previous

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();sub=parser.add_subparsers(dest='action',required=True)
    b=sub.add_parser('backup');b.add_argument('--target',type=Path,required=True);b.add_argument('--out',type=Path,required=True)
    r=sub.add_parser('restore');r.add_argument('--bundle',type=Path,required=True);r.add_argument('--name',required=True);r.add_argument('--home',type=Path,required=True)
    args=parser.parse_args()
    try:
        result=backup(args.target,args.out) if args.action=='backup' else restore(args.bundle,args.name,args.home)
        print(json.dumps({'complete':True,'result':str(result)}))
    except Exception as error:
        print(json.dumps({'complete':False,'error_type':type(error).__name__}));raise SystemExit(1)
