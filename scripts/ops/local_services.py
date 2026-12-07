"""Start only explicitly configured, project-owned local services; never stop shared services."""
from pathlib import Path
import argparse,json,os,socket,subprocess,time,hashlib,re
from urllib.request import build_opener,ProxyHandler
from urllib.parse import urlsplit
ROOT=Path(__file__).resolve().parents[2]

def load(file):
    file=Path(file).resolve()
    if not file.is_relative_to(ROOT/'var/config'):raise RuntimeError('services_configuration_outside_var')
    spec=json.loads(file.read_text('utf-8'))
    if spec.get('schema')!=1:raise RuntimeError('services_schema_invalid')
    for key in ['cluster','bin','identity','admin_file']:
        path=Path(spec['database'][key])
        if not path.is_absolute() or not path.resolve().is_relative_to(ROOT/'var'):raise RuntimeError('database_path_outside_var')
    if spec.get('model'):
        for key in ['models','identity']:
            path=Path(spec['model'][key])
            if not path.is_absolute() or not path.resolve().is_relative_to(ROOT/'var'):raise RuntimeError('model_path_outside_var')
        if spec['model'].get('port')!=11435:raise RuntimeError('model_route_invalid')
    return spec

def listening(port):
    with socket.socket() as probe:return probe.connect_ex(('127.0.0.1',int(port)))==0

def process(pid):
    from core.process_identity import inspect_process
    return inspect_process(int(pid))

def arguments(command):
    import ctypes
    from ctypes import wintypes
    count=ctypes.c_int()
    parse=ctypes.windll.shell32.CommandLineToArgvW
    parse.argtypes=[wintypes.LPCWSTR,ctypes.POINTER(ctypes.c_int)]
    parse.restype=ctypes.POINTER(wintypes.LPWSTR)
    pointer=parse(command,ctypes.byref(count))
    if not pointer:return []
    try:return [pointer[i] for i in range(count.value)]
    finally:ctypes.windll.kernel32.LocalFree(ctypes.cast(pointer,ctypes.c_void_p))

def owned(record,exe,argument):
    current=process(record['pid'])
    if not (current and current.get('executable') and
        abs(current['created_at']-record['created_at'])<1 and
        Path(current['executable']).resolve()==Path(exe).resolve()):return False
    argv=arguments(current.get('command_line') or '')
    if argument=='serve':return len(argv)==2 and argv[1]=='serve'
    return any(argv[i]=='-D' and Path(argv[i+1]).resolve()==Path(argument).resolve()
               for i in range(len(argv)-1))

def write_identity(path,pid,exe,argument):
    current=process(pid)
    if not current or not current.get('executable'):raise RuntimeError('service_identity_unavailable')
    record={'pid':pid,'created_at':current['created_at'],'exe':str(exe),'argument':argument}
    if not owned(record,exe,argument):raise RuntimeError('service_identity_mismatch')
    Path(path).parent.mkdir(parents=True,exist_ok=True);Path(path).write_text(json.dumps(record),encoding='utf-8')

def database(spec):
    import psycopg
    config=spec['database'];cluster=Path(config['cluster']);exe=Path(config['bin'])/'postgres.exe';identity=Path(config['identity'])
    url=Path(config['admin_file']).read_text('utf-8-sig').strip().replace('postgresql+psycopg:','postgresql:')
    route=urlsplit(url)
    if route.hostname!='127.0.0.1' or route.port!=int(config['port']) or route.path!='/postgres':
        raise RuntimeError('database_admin_route_mismatch')
    if listening(config['port']):
        if not identity.is_file() or not owned(json.loads(identity.read_text('utf-8-sig')),exe,str(cluster)):raise RuntimeError('database_listener_not_owned')
    else:
        if not (cluster/'PG_VERSION').is_file():raise RuntimeError('database_not_provisioned')
        control=subprocess.run([str(Path(config['bin'])/'pg_controldata.exe'),str(cluster)],capture_output=True,
                               env=dict(os.environ,LC_ALL='C',LANG='C'))
        match=re.search(rb'Database system identifier:\s*(\d+)',control.stdout)
        if control.returncode or not match or match[1].decode()!=str(config['system_identifier']):
            raise RuntimeError('database_cluster_mismatch_before_start')
        # Never remove a PID file or adopt a different running postmaster.
        status=subprocess.run([str(Path(config['bin'])/'pg_ctl.exe'),'-D',str(cluster),'status'],capture_output=True)
        if status.returncode==0:raise RuntimeError('database_running_without_expected_listener')
        with Path(config['log']).open('ab') as stream:
            result=subprocess.run([str(Path(config['bin'])/'pg_ctl.exe'),'-D',str(cluster),'-l',config['server_log'],'-o',f"-h 127.0.0.1 -p {int(config['port'])}",'-w','start'],stdout=stream,stderr=stream,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=90)
        if result.returncode:raise RuntimeError('database_start_failed')
        pid=int((cluster/'postmaster.pid').read_text('utf-8-sig').splitlines()[0]);write_identity(identity,pid,exe,str(cluster))
    with psycopg.connect(url,connect_timeout=5) as connection:
        actual=connection.execute('SHOW data_directory').fetchone()[0];system=str(connection.execute('SELECT system_identifier FROM pg_control_system()').fetchone()[0])
    if Path(actual).resolve()!=cluster.resolve() or system!=str(config['system_identifier']):raise RuntimeError('database_cluster_mismatch')

def model(spec):
    config=spec.get('model')
    if not config:return
    exe=Path(config['executable']);identity=Path(config['identity'])
    if listening(config['port']):
        if not identity.is_file() or not owned(json.loads(identity.read_text('utf-8-sig')),exe,'serve'):raise RuntimeError('model_listener_not_owned')
    else:
        if not exe.is_file() or hashlib.sha256(exe.read_bytes()).hexdigest()!=config['executable_sha256']:raise RuntimeError('model_executable_changed')
        env={k:os.environ[k] for k in ['PATH','SystemRoot','WINDIR','TEMP','TMP','LOCALAPPDATA','APPDATA','USERPROFILE'] if k in os.environ}
        env.update(OLLAMA_HOST='127.0.0.1:11435',OLLAMA_MODELS=config['models'],OLLAMA_NO_CLOUD='1',OLLAMA_NUM_PARALLEL='1',OLLAMA_MAX_LOADED_MODELS='1',OLLAMA_CONTEXT_LENGTH='8192')
        with Path(config['log']).open('ab') as stream:
            child=subprocess.Popen([str(exe),'serve'],env=env,cwd=config['models'],stdout=stream,stderr=stream,stdin=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        write_identity(identity,child.pid,exe,'serve')
        for _ in range(60):
            if child.poll() is not None:raise RuntimeError('model_start_failed')
            if listening(11435):break
            time.sleep(.5)
    opener=build_opener(ProxyHandler({}))
    # A listening socket may precede Ollama's metadata readiness during GPU discovery.
    for attempt in range(15):
        try:
            with opener.open('http://127.0.0.1:11435/api/tags',timeout=5) as response:tags=json.load(response)
            break
        except Exception:
            if attempt==14:raise RuntimeError('model_metadata_not_ready') from None
            time.sleep(1)
    if not owned(json.loads(identity.read_text('utf-8-sig')),exe,'serve'):raise RuntimeError('model_identity_changed')
    models={row['name']:row['digest'] for row in tags.get('models',[])}
    if any(models.get(name)!=digest for name,digest in config['expected_models'].items()):raise RuntimeError('model_digest_mismatch')

def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['start','database','model']);parser.add_argument('--config',type=Path,required=True);args=parser.parse_args()
    spec=load(args.config)
    if args.action!='model':database(spec)
    if args.action!='database':model(spec)
    print(json.dumps({'local_services_ready':True,'database_only':args.action=='database','inference_calls':0,'shared_service_stops':0}))
if __name__=='__main__':
    try:main()
    except Exception as error:
        code=str(error) if isinstance(error,RuntimeError) else 'local_services_failed'
        print(json.dumps({'error':code}));raise SystemExit(1)
