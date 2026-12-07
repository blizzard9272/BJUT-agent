"""Dedicated child process verifies guard without modifying pytest transport."""
import os,subprocess,sys
from pathlib import Path

def test_guard_allows_windows_event_loop_and_blocks_external(tmp_path):
    script='''
import asyncio,json,socket,sys
from security.model_network import install
from integrations.llm_client import ModelError
install(sys.argv[1])
asyncio.run(asyncio.sleep(0))
for dest in [('1.1.1.1',443),('192.168.1.1',80),('127.0.0.1',11434)]:
    with socket.socket() as s:
        try:s.connect(dest)
        except ModelError:pass
        else:raise AssertionError('unexpected send')
try:socket.getaddrinfo('example.com',443)
except ModelError:pass
else:raise AssertionError('unexpected DNS')
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as s:
    try:s.sendto(b'synthetic',('1.1.1.1',9))
    except ModelError:pass
    else:raise AssertionError('unexpected UDP')
import httpx
try:httpx.get('https://example.com',trust_env=False)
except ModelError:pass
else:raise AssertionError('unexpected HTTP')
print('asyncio initialized; six pre-send denials; zero external sends')
'''
    p=subprocess.run([sys.executable,'-c',script,str(tmp_path/'guard.jsonl')],cwd=Path(__file__).parents[1],capture_output=True,encoding='utf-8',env=dict(os.environ,PYTHONIOENCODING='utf-8'),timeout=20)
    assert p.returncode==0,p.stdout+p.stderr
