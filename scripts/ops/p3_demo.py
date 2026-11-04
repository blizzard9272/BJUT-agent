"""Separate P3 targets; never changes the public active-target selector."""
import argparse,json,os,shutil,subprocess,sys,time
from pathlib import Path
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'scripts/ops')]
HOME=ROOT/'work/P3_Intranet'
from p1_database import write_json,sha,configuration,RUNTIME,assert_target_ready,runtime_database
from p1_demo import start,stop,verify,state_path,ensure_database
from demo import exclusive
from persistence.rag_budget import RagBudget
from rag_demo import RUN_ID
from security.data_domains import policy


def backup(target):
    ensure_database()
    with exclusive(target.parent/'.in-use.lock'):
        if policy(target) is None:raise RuntimeError('P3 space required')
        folder=HOME/'backups'/('space-'+uuid4().hex[:8]);folder.mkdir(parents=True)
        from sqlalchemy.engine import make_url
        url=make_url(configuration(target)['url'])
        args=[str(RUNTIME/'postgres/bin/pg_dump.exe'),'-h','127.0.0.1','-p','55432','-U',url.username,
            '-d',url.database,'-Fc','--no-owner','--no-acl','-f',str(folder/'database.dump')]
        r=subprocess.run(args,env=dict(os.environ,PGPASSWORD=url.password),capture_output=True,
                         creationflags=subprocess.CREATE_NO_WINDOW)
        if r.returncode:raise RuntimeError('P3 dump failed')
        shutil.copytree(target.parent/'uploads',folder/'uploads')
        write_json(folder/'manifest.json',{'database':url.database,
            'files':{p.relative_to(folder).as_posix():sha(p) for p in folder.rglob('*') if p.is_file()},
            'runtime':runtime_database(target),'space':policy(target),
            'budget':RagBudget(target,RUN_ID).snapshot(),'created_at':time.time()})
        return folder


def main():
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=['start','stop','status','budget','backup','restore'])
    p.add_argument('--space',choices=['internal','public'],default='internal')
    p.add_argument('--target',type=Path)
    p.add_argument('--port',type=int)
    p.add_argument('--backup',type=Path)
    p.add_argument('--name')
    args=p.parse_args()
    target=args.target or Path(json.loads((HOME/'targets.json').read_text('utf-8'))[args.space])
    assert_target_ready(target)
    if policy(target) is None:raise RuntimeError('P3 policy not initialized')
    expected='internal_simulated' if args.space=='internal' else 'public'
    if policy(target)['data_domain']!=expected:raise RuntimeError('Server space and target domain mismatch')
    if args.action=='start':start(target,args.port or (8093 if args.space=='internal' else 8094))
    elif args.action=='stop':stop(target)
    elif args.action=='status':print(json.dumps(verify(json.loads(state_path(target).read_text('utf-8'))),ensure_ascii=False,default=str))
    elif args.action=='budget':print(json.dumps(RagBudget(target,RUN_ID).snapshot(),ensure_ascii=False))
    elif args.action=='backup':print(backup(target))
    elif args.action=='restore':
        if not args.backup or not args.name:raise ValueError('Backup and unused name required')
        from p1_restore import restore_new
        candidate=restore_new(args.backup,args.name,home=HOME)
        if policy(candidate) is None:raise RuntimeError('Restored P3 policy missing')
        print(candidate)


if __name__=='__main__':main()
