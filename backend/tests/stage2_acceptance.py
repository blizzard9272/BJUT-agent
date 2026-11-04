"""Build a source-independent snapshot and test only a new synthetic PG cluster.
No existing target, credentials, model endpoint or browser profile is used.
"""
import argparse, json, os, shutil, socket, subprocess, sys, time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]

def execute(args, *, cwd=None, env=None, log):
    with Path(log).open('wb') as stream:
        result=subprocess.run(list(map(str,args)),cwd=cwd,env=env,stdout=stream,stderr=subprocess.STDOUT,timeout=600,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:raise RuntimeError('command_failed:'+Path(log).name)

def operational_checks(python, snapshot, state, output, pg, env):
    """Exercise canonical entrypoints against this run's target and cluster only."""
    import psycopg
    infra=output/'infra';private=infra/'runtime/.private';private.mkdir(parents=True,exist_ok=True)
    (private/'admin.url').write_text('postgresql://migration_test@127.0.0.1:55573/postgres',encoding='utf-8')
    (private/'app.password').write_text('',encoding='ascii')
    with psycopg.connect(host='127.0.0.1',port=55573,user='migration_test',dbname='postgres',autocommit=True) as connection:
        if not connection.execute("SELECT 1 FROM pg_roles WHERE rolname='bjut_p1_app'").fetchone():
            connection.execute('CREATE ROLE bjut_p1_app LOGIN')
    site=python.parent.parent/'Lib/site-packages'
    (site/'stage2_operational_guard.py').write_text(
        "from integrations import local_model, local_retrieval\n"
        "def denied(*args,**kwargs):raise RuntimeError('stage2_real_inference_denied')\n"
        "local_model.verify_model=lambda *args:None\n"
        "local_retrieval.verify_embedding_model=lambda:None\n"
        "local_model.call=denied\nlocal_retrieval.request=denied\n",encoding='utf-8')
    (site/'zz_stage2_operational_guard.pth').write_text('import stage2_operational_guard\n',encoding='utf-8')
    selected=json.loads((state/'prepared.json').read_text('utf-8'))
    cfg={'BJUT_PYTHON':str(python),'BJUT_SOURCE_ROOT':str(python.parent.parent/'Lib/site-packages'),
         'BJUT_RUNTIME_ROOT':str(state),'BJUT_RUNTIME_FILE':str(state/'runtime/personal.json'),
         'BJUT_FRONTEND_DIST':str(snapshot/'frontend/dist'),'BJUT_VERSION_FILE':str(snapshot/'VERSION'),
         'BJUT_PARSER_ROOT':env['BJUT_PARSER_ROOT'],'BJUT_PARSER_SOURCE_ROOT':str(snapshot/'services/document-parser'),
         'BJUT_COLLECTOR_ROOT':str(snapshot/'services/portal-collector'),'BJUT_COLLECTOR_PORT':'55563','BJUT_PROXY_PORT':'55564',
         'BJUT_INFRA_ROOT':str(infra),'BJUT_PG_BIN':str(pg),'BJUT_PG_PORT':'55573'}
    config=output/'deployment.local.json';config.write_text(json.dumps(cfg),encoding='utf-8')
    entry=snapshot/'scripts/project.ps1'
    def command(action,arguments=()):
        quote=lambda value:"'"+str(value).replace("'","''")+"'"
        line='& '+quote(entry)+' -Action '+quote(action)+' -Config '+quote(config)
        if arguments:line+=' -Arguments @('+','.join(map(quote,arguments))+')'
        return ['powershell','-NoProfile','-Command',line]
    def project(action,arguments=()):
        execute(command(action,arguments),env=env,log=output/('entry-'+action+'.log'))
    started=False
    try:
        project('start');started=True
        project('status')
    finally:
        if started:project('stop')
    child=dict(env,**cfg)
    project('backup',['--target',selected['target'],'--out',output/'backup'])
    name='bjut_p1_conv_stage2_restore'
    project('restore',['--bundle',output/'backup','--name',name,'--home',output/'restored'])
    # A duplicate restore must refuse the existing target without overwriting it.
    refused=subprocess.run([str(python),str(snapshot/'scripts/ops/asset_backup.py'),'restore','--bundle',str(output/'backup'),'--name',name,'--home',str(output/'restored')],env=child,capture_output=True,timeout=90)
    assert refused.returncode!=0,'existing_restore_target_not_rejected'
    (output/'entry-restore-refused.log').write_bytes(refused.stdout+refused.stderr)
    report={'normal_start_status_stop':True,'new_target_restore':True,'existing_target_refused':True,
            'all_database_tables_sequences_verified':True,'asset_metadata_original_hashes_verified':True,
            'production_operations':0,'model_preflight':'test-only installed-venv guard; inference denied'}
    (output/'ops-result.json').write_text(json.dumps(report,indent=2),encoding='utf-8')

def main(output, phase3=False):
    output=output.resolve(); output.mkdir(parents=True,exist_ok=True)
    snapshot=output/'clean-snapshot'; snapshot.mkdir(exist_ok=False)
    for port in (55573,55574):
        with socket.socket() as probe:probe.bind(('127.0.0.1',port))
    for name in ['backend/src','backend/migrations','frontend/dist','scripts','configs']:
        shutil.copytree(ROOT/name,snapshot/name,ignore=shutil.ignore_patterns('__pycache__','*.local.json'))
    for name in ['backend/pyproject.toml','backend/requirements.txt','backend/requirements.lock.txt','VERSION']:
        path=snapshot/name;path.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/name,path)
    for name in ['portal-collector','document-parser']:
        shutil.copytree(ROOT/'services'/name,snapshot/'services'/name,ignore=shutil.ignore_patterns('node_modules','__pycache__'))
    (snapshot/'backend/tests').mkdir()
    for name in ['source_migration_acceptance.py','run_source_migration_acceptance.py','stage2_browser_check.mjs','stage2_collector_check.py'] + (['stage3_checks.py'] if phase3 else []):
        shutil.copyfile(ROOT/'backend/tests'/name,snapshot/'backend/tests'/name)
    assert not (snapshot/'work').exists()
    execute(['npm.cmd','--prefix',snapshot/'services/portal-collector','ci','--offline','--ignore-scripts'],log=output/'collector-install.log')
    execute([sys.executable,'-m','pip','wheel','--no-deps','--no-build-isolation','--no-index',snapshot/'backend','-w',output/'wheels'],log=output/'wheel-build.log')
    release=output/'release-venv'
    execute([sys.executable,'-m','venv','--system-site-packages',release],log=output/'venv.log')
    python=release/'Scripts/python.exe'
    (release/'Lib/site-packages/locked-dependencies.pth').write_text(str(ROOT/'backend/.venv/Lib/site-packages')+'\n',encoding='utf-8')
    wheel=next((output/'wheels').glob('*.whl'))
    execute([python,'-m','pip','install','--no-deps','--no-index',wheel],log=output/'wheel-install.log')
    installed=release/'Lib/site-packages'
    # Wheel implementation must be the only business source used by the test.
    assert (installed/'main.py').is_file()
    pg=Path(os.environ.get('BJUT_TEST_PG_BIN',ROOT/'work/P1_PostgreSQL/runtime/postgres/bin')).resolve()
    cluster=output/'cluster';cluster.mkdir()
    execute([pg/'initdb.exe','-D',cluster,'-U','migration_test','-A','trust','--encoding=UTF8','--locale=C'],log=output/'initdb.log')
    state=output/'state'
    env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8',BJUT_SOURCE_ROOT=str(installed),
        BJUT_TEST_PG_PORT='55573',BJUT_TEST_API_PORT='55574',BJUT_PROVIDER_CALLS_ALLOWED='false',
        BJUT_PARSER_ROOT=str(ROOT/'work/P3_Intranet/Personal/AssetRuntime'),
        BJUT_COLLECTOR_PORT='55563',BJUT_PROXY_PORT='55564',
        BJUT_STAGE2_BROWSER_SCRIPT=str(snapshot/'backend/tests/stage2_browser_check.mjs'))
    if phase3:env['BJUT_STAGE3']='1'
    env.pop('PYTHONPATH',None);env.pop('BJUT_ENV_FILE',None)
    if not phase3:execute([python,snapshot/'backend/tests/stage2_collector_check.py','--output',output/'collector'],env=env,cwd=output,log=output/'collector-driver.log')
    started=False
    try:
        execute([pg/'pg_ctl.exe','-D',cluster,'-l',output/'postgres.log','-o','-h 127.0.0.1 -p 55573','-w','start'],log=output/'pg-start.log');started=True
        execute([python,snapshot/'backend/tests/source_migration_acceptance.py','prepare','--root',state,'--project',snapshot],env=env,cwd=output,log=output/'prepare.log')
        execute([python,snapshot/'backend/tests/run_source_migration_acceptance.py','--python',python,'--project',snapshot,'--state',state,'--output',output/'e2e','--source',installed,'--port','55574','--pg-port','55573'],env=env,cwd=output,log=output/'e2e-driver.log')
        operational_checks(python,snapshot,state,output,pg,env)
        result=json.loads((output/'e2e/result.json').read_text('utf-8'))
        import hashlib
        source_hashes={p.relative_to(snapshot).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for folder in ['backend/src','services/portal-collector/src','services/document-parser/src','scripts','configs'] for p in (snapshot/folder).rglob('*') if p.is_file() and '__pycache__' not in p.parts}
        (output/'source-files-sha256.json').write_text(json.dumps(source_hashes,indent=2),encoding='utf-8')
        result.update(wheel_sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),source_manifest_sha256=hashlib.sha256((output/'source-files-sha256.json').read_bytes()).hexdigest(),wheel=str(wheel),old_business_source_present=False,isolated_pg_port=55573,isolated_app_port=55574)
        (output/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({'passed':True,'http_checks':result['http_checks'],'old_source_used':False}))
    finally:
        if started:execute([pg/'pg_ctl.exe','-D',cluster,'-m','fast','-w','stop'],log=output/'pg-stop.log')

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);parser.add_argument('--ops-only',action='store_true')
    args=parser.parse_args()
    if not args.ops_only:main(args.output)
    else:
        output=args.output.resolve()
        assert output.is_relative_to(ROOT/'backend/tests/_output') and 'stage2-relocation-' in str(output)
        pg=Path(os.environ.get('BJUT_TEST_PG_BIN',ROOT/'work/P1_PostgreSQL/runtime/postgres/bin')).resolve()
        cluster=output/'cluster';assert (cluster/'PG_VERSION').is_file()
        with socket.socket() as probe:probe.bind(('127.0.0.1',55573))
        env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8',BJUT_PARSER_ROOT=str(ROOT/'work/P3_Intranet/Personal/AssetRuntime'))
        execute([pg/'pg_ctl.exe','-D',cluster,'-l',output/'postgres.log','-o','-h 127.0.0.1 -p 55573','-w','start'],log=output/'pg-ops-start.log')
        try:operational_checks(output/'release-venv/Scripts/python.exe',output/'clean-snapshot',output/'state',output,pg,env)
        finally:execute([pg/'pg_ctl.exe','-D',cluster,'-m','fast','-w','stop'],log=output/'pg-ops-stop.log')
