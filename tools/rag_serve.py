"""Serve the RAG demo from its fixed SQLite copy."""
from contextlib import asynccontextmanager
import json, os, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
def main():
 import msvcrt, uvicorn
 from main import create_app
 cfg=json.loads(Path(sys.argv[1]).read_text('utf-8')); db=Path(cfg['database'])
 if (db.parent.parent/'postgres-cutover.json').exists():
  raise RuntimeError('SQLite source was frozen by P1 cutover; use tools/Rag.ps1')
 os.environ.update(BJUT_PROVIDER_CALLS_ALLOWED='true',BJUT_EMBEDDING_ENABLED='true',BJUT_M62_REAL_MODE='false')
 with (db.parent/'.in-use.lock').open('a+b') as lock:
  lock.seek(0); msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
  app=create_app(db,frontend_dist=Path(cfg['frontend_dist']),runtime_info=cfg['runtime'])
  uvicorn.run(app,host='127.0.0.1',port=cfg['port'],log_level='info')
if __name__=='__main__': main()
