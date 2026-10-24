"""One local process, latest API plus a frozen Vite build, on a persistent copy."""
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from demo_data import tables, originals, assert_preserved, table_summary, write_json


def main():
    import msvcrt
    import uvicorn
    from main import create_app
    from retrieval import build_index

    config = json.loads(Path(sys.argv[1]).read_text('utf-8'))
    db = Path(config['database'])
    # Defense in depth: this entry point can never send a paid model request.
    os.environ.update(BJUT_PROVIDER_CALLS_ALLOWED='false', BJUT_EMBEDDING_ENABLED='false',
                      DASHSCOPE_API_KEY='', BJUT_EMBEDDING_API_KEY='')
    with (db.parent / '.in-use.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        before, files = tables(db), originals(db.parent / 'uploads')
        app = create_app(db, frontend_dist=Path(config['frontend_dist']), runtime_info=config['runtime'])
        original_lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(application):
            async with original_lifespan(application):
                after = tables(db)
                assert_preserved(before, after)
                if files != originals(db.parent / 'uploads'):
                    raise ValueError('Originals changed during migration')
                # Empty installation is usable immediately, without invented seed records.
                if not before:
                    build_index(db)
                write_json(Path(config['audit']), {'passed': True, 'old_tables': table_summary(before),
                    'new_tables': table_summary(tables(db)), 'originals': files,
                    'old_columns_rows_preserved': True, 'provider_calls_allowed': False})
                yield

        app.router.lifespan_context = lifespan
        uvicorn.run(app, host='127.0.0.1', port=config['port'], log_level='info')


if __name__ == '__main__':
    main()
