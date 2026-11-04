"""Owned WSL Ollama + separate P3.2 application. Never selects public/P3.1."""
import argparse,ipaddress,json,os,shlex,subprocess,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'scripts/ops')]
OUT=ROOT/'work/P3_Intranet/Ollama'
from p1_database import write_json,sha
from demo import process_tree,stop_owned,alive
from integrations.local_model import route, verify_model, snapshot
from p1_demo import start,stop,verify,state_path,owned_application_alive
UNIT='bjut-p32-ollama'
WSL_ROOT='/mnt/d/SoftwareProjects/BJUT-agent/work/P3_Intranet/Ollama'

def wsl(*args):
    result=subprocess.run(['wsl.exe','-d','Ubuntu','-u','root','--exec',*args],capture_output=True,timeout=45)
    if result.returncode:raise RuntimeError('Owned WSL operation failed: '+result.stderr.decode('utf-8','replace')[-1500:])
    return result.stdout.decode('utf-8','replace')

def local_service_policy_verified(evidence, logs):
    """Compare systemd address sets semantically; output ordering is not policy."""
    properties = {}
    for line in evidence.splitlines():
        key, separator, value = line.partition('=')
        if separator:
            if key in properties:
                return False
            properties[key] = value
    try:
        def networks(key):
            return {ipaddress.ip_network(item, strict=False)
                    for item in shlex.split(properties[key])}
        deny = networks('IPAddressDeny')
        allow = networks('IPAddressAllow')
        environment = shlex.split(properties['Environment'])
        pid = int(properties['MainPID'])
    except (KeyError, ValueError):
        return False
    return (pid > 0
            and 'OLLAMA_NO_CLOUD=1' in environment
            and 'OLLAMA_HOST=127.0.0.1:11435' in environment
            and deny == {ipaddress.ip_network('0.0.0.0/0'), ipaddress.ip_network('::/0')}
            and allow == {ipaddress.ip_network('127.0.0.1/32'), ipaddress.ip_network('::1/128')}
            and 'Ollama cloud disabled: true' in logs)

def ensure_model():
    keep=OUT/'wsl-keepalive.json'
    if not keep.exists() or not alive(json.loads(keep.read_text('utf-8'))['processes']):
        with (OUT/'wsl-keepalive.log').open('ab') as log:
            proc=subprocess.Popen(['wsl.exe','-d','Ubuntu','--exec','sleep','infinity'],stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
        write_json(keep,{'processes':process_tree(proc.pid)})
    loaded=wsl('systemctl','show',UNIT,'-p','LoadState','--value').strip()=='loaded'
    active=wsl('systemctl','show',UNIT,'-p','ActiveState','--value').strip() if loaded else ''
    if active!='active':
        # A stopped transient unit may linger until systemd garbage collection.
        if loaded:wsl('systemctl','reset-failed',UNIT)
        wsl('systemd-run','--unit='+UNIT,'--property=WorkingDirectory=/mnt/d/SoftwareProjects/BJUT-agent',
            '--property=IPAddressDeny=any','--property=IPAddressAllow=127.0.0.1/32 ::1/128',
            '--property=IPAccounting=yes',
            '--property=ExecStartPre=/usr/bin/python3 '+'/mnt/'+ROOT.drive[0].lower()+ROOT.as_posix()[2:]+'/scripts/ops/wsl_egress_probe.py',
            '--setenv=HOME=/root','--setenv=OLLAMA_HOST=127.0.0.1:11435',
            '--setenv=OLLAMA_MODELS='+WSL_ROOT+'/models','--setenv=OLLAMA_NO_CLOUD=1',
            '--setenv=OLLAMA_NUM_PARALLEL=1','--setenv=OLLAMA_MAX_LOADED_MODELS=1',
            '--setenv=OLLAMA_CONTEXT_LENGTH=8192','/usr/local/bin/ollama','serve')
    for _ in range(20):
        evidence=wsl('systemctl','show',UNIT,'-p','MainPID','-p','ExecStart','-p','Environment','-p','IPAddressDeny','-p','IPAddressAllow')
        invocation=wsl('systemctl','show',UNIT,'-p','InvocationID','--value').strip()
        logs=wsl('journalctl','_SYSTEMD_INVOCATION_ID='+invocation,'--no-pager','--grep=Ollama cloud disabled','-n','1')
        if 'Ollama cloud disabled: true' in logs:break
        time.sleep(.2)
    if not local_service_policy_verified(evidence, logs):
        raise RuntimeError('Pure local Ollama state not verified')
    (OUT/'ollama-service.txt').write_text(evidence+'\n'+logs,encoding='utf-8')

def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['start','stop','status','calls','backup','restore']);p.add_argument('--backup',type=Path);p.add_argument('--name');p.add_argument('--target',type=Path);p.add_argument('--port',type=int,default=8097);args=p.parse_args()
    target=args.target or Path(json.loads((OUT/'target.json').read_text('utf-8'))['target'])
    if target==Path(json.loads((OUT.parent/'targets.json').read_text('utf-8'))['internal']):raise RuntimeError('Original P3.1 target refused')
    if args.port in {8092,8093}:raise RuntimeError('Protected application port')
    config=route(target)
    if not config:raise RuntimeError('P3.2 route required; explicit offline setup first')
    if args.action=='start':
        ensure_model();verify_model(config);start(target,args.port)
    elif args.action=='stop':
        stop(target)
        for state_file in (OUT/'targets').glob('*/services.json'):
            state=json.loads(state_file.read_text('utf-8'))
            if (Path(state['database']).resolve()!=target.resolve() and state['runtime'].get('local_model_only')
                    and owned_application_alive(state)):
                print('Stopped selected P3.2 app; local model retained for another owned P3.2 app')
                return
        # Only our fixed unit; never stops Ubuntu, PG, or original Ollama.
        if wsl('systemctl','show',UNIT,'-p','LoadState','--value').strip()=='loaded':
            wsl('systemctl','stop',UNIT)
        keep=OUT/'wsl-keepalive.json'
        if keep.exists() and alive(json.loads(keep.read_text('utf-8'))['processes']):stop_owned(keep)
        print('Stopped owned P3.2 app, model unit and WSL keepalive')
    elif args.action=='status':
        verify_model(config);print(json.dumps(verify(json.loads(state_path(target).read_text('utf-8'))),ensure_ascii=False,default=str))
    elif args.action=='calls':print(json.dumps(snapshot(target),ensure_ascii=False,indent=2))
    elif args.action=='backup':
        import p3_demo
        p3_demo.HOME=OUT
        print(p3_demo.backup(target))
    elif args.action=='restore':
        from p1_restore import restore_new
        if not args.backup or not args.name:raise RuntimeError('Backup and new unused name required')
        candidate=restore_new(args.backup,args.name,home=OUT)
        if not route(candidate):raise RuntimeError('Restored local route missing')
        descriptor=json.loads(candidate.read_text('utf-8'));descriptor['local_model_only']=True
        write_json(candidate,descriptor)
        print(candidate)

if __name__=='__main__':main()
