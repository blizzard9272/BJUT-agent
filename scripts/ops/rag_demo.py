"""Fixed-data launcher for the 2026-10-18 RAG demonstration."""
import json, os, shutil, socket, subprocess, sys, time
from pathlib import Path
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[2]
HOME=ROOT/'work'/'RAG_今晚'/'demo'
SOURCE=ROOT/'work'/'M6.1'/'demo'/'data'
PYTHON=ROOT/'backend'/'.venv'/'Scripts'/'python.exe'
PORT_DEFAULT=8092
RUN_ID='BJUT-RAG-20261018-1'
sys.path.insert(0,str(ROOT/'scripts/ops'))
from persistence.rag_budget import initialize as initialize_budget, RagBudget
from retrieval.search import load_snapshot, prepare_embeddings
from integrations.embedding_client import EmbeddingSettings, EmbeddingClient
from demo import exclusive, process_tree, stop_owned, alive, verify_runtime, source_hash, tree_hash

def write_json(path,value):
 path=Path(path); path.parent.mkdir(parents=True,exist_ok=True); temp=path.with_suffix(path.suffix+'.tmp')
 temp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8'); temp.replace(path)

def check_port(port):
 if port in (8001,8088,8091) or not 1024<=port<=65535: raise ValueError('Use the dedicated RAG port; 8001/8088/8091 are reserved')
 with socket.socket() as s:
  s.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
  try:s.bind(('127.0.0.1',port))
  except OSError:raise RuntimeError(f'Port {port} is occupied; existing process retained. Use -Port <free-port>.') from None

def prepare_home():
 HOME.mkdir(parents=True,exist_ok=True)
 db=HOME/'data'/'bjut.sqlite3'
 if not HOME.joinpath('data').exists():
  if not SOURCE.is_dir(): raise RuntimeError('Frozen M6.1 demo baseline is unavailable')
  HOME.joinpath('.copying').write_text('copy in progress',encoding='ascii')
  shutil.copytree(SOURCE,HOME/'data',ignore=shutil.ignore_patterns('.in-use.lock'))
  HOME.joinpath('.copying').unlink()
  write_json(HOME/'baseline.json',{'source':'work/M6.1/demo/data','database_bytes':db.stat().st_size,'source_sha256':source_hash()})
 if HOME.joinpath('.copying').exists() or not db.is_file(): raise RuntimeError('Persistent data copy is incomplete; inspect RAG demo data before starting')
 initialize_budget(HOME/'data'/'budget.sqlite3',RUN_ID)
 budget=RagBudget(HOME/'data'/'budget.sqlite3',RUN_ID)
 return db,budget

def prepare_index(db,budget,*,reuse_only=False):
 settings=EmbeddingSettings.load()
 if not settings.enabled: raise RuntimeError('Embedding must be enabled for this RAG demo')
 settings.validate()
 state,documents,rows,_=load_snapshot(db)
 from persistence.storage import connect
 import sqlite3
 with connect(db) as c:
  table=c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embedding_index_state'").fetchone()
  saved=c.execute('SELECT status,source_checksum FROM embedding_index_state WHERE namespace=?',(settings.namespace(),)).fetchone() if table else None
 if saved and saved['status']=='ready' and saved['source_checksum']==state['checksum']:
  return {'status':'reused','document_chunks':len(rows),'new_chunks_embedded':0,'embedding_requests':0,'embedding_items':0}
 if reuse_only: raise RuntimeError('Imported semantic index is not reusable; startup refuses document Embedding')
 before=budget.snapshot()
 result=prepare_embeddings(db,EmbeddingClient(settings=settings))
 if result.get('status')!='ready': raise RuntimeError('Initial semantic index failed; inspect runtime log and budget ledger')
 after=budget.snapshot()
 return {'status':'ready','document_chunks':len(rows),'new_chunks_embedded':result.get('embedded_chunks',0),
         'embedding_requests':after['embedding_requests']-before['embedding_requests'],
         'embedding_items':after['embedding_items']-before['embedding_items']}

def start(port):
 state_path=HOME/'services.json'
 if state_path.exists():
  saved=json.loads(state_path.read_text('utf-8'))
  if alive(saved.get('processes',[])):
   stop_owned(state_path,True)
   if saved['port']!=port: raise RuntimeError('RAG demo already runs at its recorded port; stop it first')
   verify_runtime(saved); print(saved['url'],flush=True); return
 check_port(port)
 db,budget=prepare_home()
 for key in ('DASHSCOPE_API_KEY','BJUT_EMBEDDING_API_KEY','FIRECRAWL_API_KEY','BJUT_MODEL','BJUT_MODEL_BASE_URL','BJUT_MODEL_REGION','BJUT_EMBEDDING_MODEL','BJUT_EMBEDDING_DIMENSIONS','BJUT_EMBEDDING_REGION','BJUT_EMBEDDING_BASE_URL'):
  os.environ.pop(key,None)
 os.environ.update(BJUT_PROVIDER_CALLS_ALLOWED='true',BJUT_EMBEDDING_ENABLED='true',BJUT_EMBEDDING_MODEL='text-embedding-v4',
  BJUT_EMBEDDING_DIMENSIONS='1024',BJUT_EMBEDDING_REGION='cn-beijing',BJUT_RAG_BUDGET_DB=str((HOME/'data'/'budget.sqlite3').resolve()),
  BJUT_RAG_RUN_ID=RUN_ID,BJUT_M62_REAL_MODE='false')
 audit=prepare_index(db,budget)
 run=HOME/'runs'/uuid4().hex; run.mkdir(parents=True)
 clean=dict(os.environ)
 for key in ('DASHSCOPE_API_KEY','BJUT_EMBEDDING_API_KEY','FIRECRAWL_API_KEY','BJUT_MODEL','BJUT_MODEL_BASE_URL','BJUT_MODEL_REGION','BJUT_EMBEDDING_MODEL','BJUT_EMBEDDING_DIMENSIONS','BJUT_EMBEDDING_REGION','BJUT_EMBEDDING_BASE_URL','BJUT_EMBEDDING_ENABLED','BJUT_PROVIDER_CALLS_ALLOWED','BJUT_RAG_BUDGET_DB','BJUT_RAG_RUN_ID','BJUT_M62_REAL_MODE','BJUT_M62_PROVIDER_AUTHORIZED','BJUT_M62_BUDGET_DB','BJUT_M62_RUN_ID'):
  clean.pop(key,None)
 clean.update(PYTHONIOENCODING='utf-8',BJUT_PROVIDER_CALLS_ALLOWED='true',BJUT_EMBEDDING_ENABLED='true',
  BJUT_EMBEDDING_MODEL='text-embedding-v4',BJUT_EMBEDDING_DIMENSIONS='1024',BJUT_EMBEDDING_REGION='cn-beijing',
  BJUT_RAG_BUDGET_DB=str((HOME/'data'/'budget.sqlite3').resolve()),BJUT_RAG_RUN_ID=RUN_ID,BJUT_M62_REAL_MODE='false')
 with (run/'build.log').open('w',encoding='utf-8') as log:
  built=subprocess.run(['cmd.exe','/d','/c','npm','run','build'],cwd=ROOT/'frontend',env=clean,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
 if built.returncode: raise RuntimeError('Frontend build failed; inspect '+str(run/'build.log'))
 shutil.copytree(ROOT/'frontend'/'dist',run/'dist')
 runtime={'mode':'rag-real','instance_id':run.name,'source_sha256':source_hash(),'build_sha256':tree_hash(run/'dist'),
  'provider_calls_allowed':True,'budget_limits_enforced':False,'budget_usage_recorded':True,
  'run_id':RUN_ID,'embedding_model':'text-embedding-v4','embedding_dimensions':1024,'index_startup':audit}
 config={'database':str(db.resolve()),'frontend_dist':str((run/'dist').resolve()),'port':port,'runtime':runtime,'budget_db':str((HOME/'data'/'budget.sqlite3').resolve()),'run_id':RUN_ID}
 config_path=run/'config.json'; write_json(config_path,config)
 with (run/'server.log').open('w',encoding='utf-8') as log:
  proc=subprocess.Popen([str(PYTHON),str(ROOT/'scripts/ops'/'rag_serve.py'),str(config_path)],cwd=ROOT/'backend',env=clean,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
 state={'url':f'http://127.0.0.1:{port}','port':port,'runtime':runtime,'database':str(db),'budget_database':str(HOME/'data'/'budget.sqlite3'),'frontend_dist':str(run/'dist'),'run':str(run),'processes':[]}
 try:
  state['processes']=process_tree(proc.pid)
  if not state['processes']: raise RuntimeError('RAG server exited before identity capture')
  write_json(state_path,state)
  import httpx
  for _ in range(200):
   if proc.poll() is not None: raise RuntimeError('RAG server startup failed; inspect '+str(run/'server.log'))
   try: verify_runtime(state); break
   except httpx.HTTPError: time.sleep(.1)
  else: raise RuntimeError('RAG server readiness timed out; inspect '+str(run/'server.log'))
  state['processes']=process_tree(proc.pid); write_json(state_path,state); stop_owned(state_path,True)
  write_json(HOME/'startup-audit.json',{'url':state['url'],'data_dir':str(HOME/'data'),'database':str(db),'ledger':str(HOME/'data'/'budget.sqlite3'),'index':audit,'runtime':runtime})
  print(state['url'],flush=True)
 except BaseException:
  if proc.poll() is None:
   state['processes']=process_tree(proc.pid); write_json(state_path,state); stop_owned(state_path)
  raise

def main():
 # A completed P1 cutover is authoritative; never silently reopen the frozen
 # SQLite ledger or knowledge base via the historical launcher.
 active=ROOT/'work/P1_PostgreSQL/active-target.json'
 if active.exists():
  from p1_demo import main as p1_main
  return p1_main()
 if (ROOT/'work/P1_PostgreSQL/frozen-source.json').exists() and any(arg=='start' for arg in sys.argv[1:]):
  raise RuntimeError('P1 migration froze the SQLite source; complete PostgreSQL cutover first. SQLite startup refused.')
 import argparse
 parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('action',choices=['start','stop','status','budget']); parser.add_argument('--port',type=int,default=PORT_DEFAULT); args=parser.parse_args()
 HOME.mkdir(parents=True,exist_ok=True)
 with exclusive(HOME/'.launcher.lock'):
  state_path=HOME/'services.json'
  if args.action=='budget':
   path=HOME/'data'/'budget.sqlite3'
   if not path.is_file(): raise RuntimeError('Persistent budget ledger is missing; it was not created or reset')
   print(json.dumps(RagBudget(path,RUN_ID).snapshot(),ensure_ascii=False,indent=2)); return
  if args.action=='start': start(args.port); return
  if not state_path.exists(): print('No owned RAG demo instance recorded; persistent data retained.'); return
  state=json.loads(state_path.read_text('utf-8')); stop_owned(state_path,True)
  if args.action=='status':
   if not alive(state['processes']): print('RAG demo stopped; persistent data retained.')
   else: verify_runtime(state); print(state['url'])
  else: stop_owned(state_path); print('RAG demo stopped; persistent data retained.')
if __name__=='__main__': main()
