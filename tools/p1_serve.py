"""Serve a P1 PostgreSQL target; no SQLite fallback path."""
import json,os,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
def main():
    import uvicorn
    from demo import exclusive
    cfg=json.loads(Path(sys.argv[1]).read_text('utf-8'))
    if cfg['runtime'].get('local_model_only'):
        from local_network import install
        install(Path(sys.argv[1]).parent/'network.jsonl')
    from main import create_app
    target=Path(cfg['database'])
    assert target.name=='bjut.pg.json'
    from p1_database import assert_target_ready
    assert_target_ready(target)
    with exclusive(target.parent/'.in-use.lock'):
        app=create_app(target,frontend_dist=Path(cfg['frontend_dist']),runtime_info=cfg['runtime'])
        uvicorn.run(app,host='127.0.0.1',port=cfg['port'],log_level='info',timeout_graceful_shutdown=90)
if __name__=='__main__':main()
