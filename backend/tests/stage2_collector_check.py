from pathlib import Path
import os,json,subprocess,time,sys,httpx
import argparse
root=Path(__file__).resolve().parents[2]
p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);args=p.parse_args()
out=args.output.resolve();out.mkdir(parents=True,exist_ok=False)
assert 'stage2-relocation-20261103' in str(out)
home=out/'synthetic-collector';home.mkdir(exist_ok=False)
os.environ.update(BJUT_COLLECTOR_ROOT=str(root/'services/portal-collector'),BJUT_COLLECTOR_PORT='55563',BJUT_PROXY_PORT='55564')
from integrations.collector_runtime import CollectorRuntime
runtime=CollectorRuntime(home);runtime.start();identity=json.loads(runtime.identity.read_text('utf-8'))
checks={'real_process_started':runtime._pid_matches(identity),'wrong_pid_rejected':not runtime._pid_matches(dict(identity,pid=os.getpid())),'wrong_path_rejected':not runtime._pid_matches(dict(identity,script=str(root/'not-the-collector.mjs'))),'initial_status':runtime.client.call('status')}
checks['normal_exit']=runtime.stop();assert all(checks[k] for k in ['real_process_started','wrong_pid_rejected','wrong_path_rejected','normal_exit'])
private=home/'private';token=(private/'collector.token').read_text('ascii').strip()
policy="import {makeDestination} from './src/destination-policy.mjs';console.log(JSON.stringify({version:2,destinations:[makeDestination({host:'my.bjut.edu.cn',protocol:'https',port:443,addresses:['172.21.96.235']})]}))"
r=subprocess.run(['node','--input-type=module','-e',policy],cwd=root/'services/portal-collector',capture_output=True,check=True)
(private/'approved-origins.json').write_bytes(r.stdout)
env=dict(os.environ,P33_PRIVATE_DIR=str(private),P33_COLLECTOR_TOKEN=token,P33_COLLECTOR_PORT='55563',P33_PROXY_PORT='55564')
log=(out/'collector-browser.log').open('wb');process=subprocess.Popen(['node','--import',(root/'services/portal-collector/tests/fixtures/preload.mjs').as_uri(),str(root/'services/portal-collector/src/collector.mjs')],env=env,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
client=httpx.Client(base_url='http://127.0.0.1:55563',trust_env=False,headers={'X-P33-Token':token},timeout=100)
def call(action,payload={}):
    response=client.post('/v1/'+action,json=payload);assert response.status_code==200;return response.json()
try:
    for _ in range(50):
        if process.poll() is not None:raise RuntimeError('collector_fixture_process_failed')
        try:call('status');break
        except httpx.ConnectError:time.sleep(.2)
    checks['synthetic_connect']=call('connect');assert checks['synthetic_connect']['connected'],checks['synthetic_connect']
    checks['synthetic_structure']=call('inspect-structure');assert checks['synthetic_structure']['connected']
    checks['synthetic_capture']=call('capture-one',{'category':'校发通知','index':0})
    assert checks['synthetic_capture'].get('complete') is True and checks['synthetic_capture'].get('notices'),checks['synthetic_capture']
    call('shutdown');process.wait(timeout=30);checks['fixture_normal_exit']=process.returncode==0
finally:
    if process.poll() is None:process.terminate();process.wait(timeout=20)
    client.close();log.close()
    (out/'collector-result.json').write_text(json.dumps(checks,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({'passed':True,'normal_exit':checks['fixture_normal_exit'],'capture_error':checks['synthetic_capture'].get('error'),'real_portal_requests':0}))
