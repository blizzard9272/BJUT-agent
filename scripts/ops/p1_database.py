"""P1 database administration. Never prints credential URLs."""
import argparse, hashlib, json, os, re, secrets, shutil, sqlite3, sys
from datetime import datetime, timezone
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
import psycopg
from psycopg import sql
from sqlalchemy import create_engine
from alembic import command
from alembic.config import Config
from persistence.postgres_store import configuration, engine_for, runtime_database
from retrieval.vector_cache import digest
from integrations.embedding_client import unit_vector
from persistence.postgres_vectors import save_vector
from persistence.postgres_store import Connection
HOME=Path(os.environ.get('BJUT_INFRA_ROOT',str(ROOT/'var/infra/postgresql')))
RUNTIME=HOME/'runtime'
PORT=int(os.environ.get('BJUT_PG_PORT','55433'))
PG_BIN=Path(os.environ.get('BJUT_PG_BIN',str(RUNTIME/'postgres/bin')))

def write_json(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str)+'\n',encoding='utf-8')
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def bootstrap():
    private=RUNTIME/'.private';private.mkdir(exist_ok=True)
    admin_file=private/'admin.url'
    if not admin_file.exists():
        admin_password=secrets.token_hex(32)
        with psycopg.connect(host='127.0.0.1',port=PORT,user='bjut_admin',dbname='postgres',autocommit=True) as c:
            c.execute(sql.SQL('ALTER ROLE bjut_admin PASSWORD {}').format(sql.Literal(admin_password)))
        admin_file.write_text(f'postgresql+psycopg://bjut_admin:{admin_password}@127.0.0.1:{PORT}/postgres',encoding='utf-8')
        (RUNTIME/'cluster/pg_hba.conf').write_text('host all all 127.0.0.1/32 scram-sha-256\nhost all all ::1/128 reject\n',encoding='ascii')
        import subprocess
        subprocess.run([str(PG_BIN/'pg_ctl.exe'),'-D',str(RUNTIME/'cluster'),'reload'],check=True,capture_output=True)
    return admin_file.read_text('utf-8').replace('postgresql+psycopg:', 'postgresql:')

def create_target(name, *, home=None):
    validate_target_name(name)
    from operation_lock import exclusive
    selected=Path(home).resolve() if home else HOME
    with exclusive(selected/'.target-locks'/(name+'.lock')):
        return _create_target(name,home=selected)

def validate_target_name(name):
    if not re.fullmatch(r'bjut_p1_[a-z0-9_]+',name) or len(name)>63:
        raise ValueError('Only task-owned database names up to 63 ASCII characters allowed')

def assert_target_ready(target):
    """A partial restore must never become a launch/cutover candidate."""
    target=Path(target).resolve()
    state=target.parent.parent/'restore-state.json'
    descriptor=json.loads(target.read_text('utf-8')) if target.exists() else {}
    restore_id=descriptor.get('restore_id')
    if restore_id and not state.exists():
        raise RuntimeError('Restore completion state missing; target cannot be selected')
    if state.exists():
        value=json.loads(state.read_text('utf-8'))
        if (value.get('status')!='complete' or value.get('target')!=str(target)
            or (restore_id and restore_id!=value.get('restore_id'))):
            raise RuntimeError('Restore target is incomplete/failed; use a new target name')

def _create_target(name, *, home=None):
    target=(home or HOME)/'targets'/name/'data/bjut.pg.json'
    if target.exists():
        assert_target_ready(target)
        return target
    if os.path.lexists(target.parent.parent):
        raise RuntimeError('Target directory already exists; refusing to adopt partial data/originals')
    if os.path.lexists(RUNTIME/'.private'/(name+'.url')):
        raise RuntimeError('Target credentials already exist; refusing to overwrite')
    admin=bootstrap()
    private=RUNTIME/'.private'
    role='bjut_p1_app'; role_file=private/'app.password'
    with psycopg.connect(admin,autocommit=True) as c:
        if not c.execute('SELECT 1 FROM pg_roles WHERE rolname=%s',(role,)).fetchone():
            password=secrets.token_hex(32);role_file.write_text(password,encoding='ascii')
            c.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {}').format(sql.Identifier(role),sql.Literal(password)))
        if c.execute('SELECT 1 FROM pg_database WHERE datname=%s',(name,)).fetchone():
            raise RuntimeError('Existing database has no target descriptor; refusing to adopt')
        c.execute(sql.SQL('CREATE DATABASE {} OWNER {} TEMPLATE template0 ENCODING {} LC_COLLATE {} LC_CTYPE {}').format(sql.Identifier(name),sql.Identifier(role),sql.Literal('UTF8'),sql.Literal('C'),sql.Literal('C')))
    with psycopg.connect(admin.rsplit('/',1)[0]+'/'+name,autocommit=True) as c:c.execute('CREATE EXTENSION vector')
    password=role_file.read_text('ascii')
    credentials=private/(name+'.url')
    credentials.write_text(f'postgresql+psycopg://{role}:{password}@127.0.0.1:{PORT}/{name}',encoding='utf-8')
    write_json(target,{'backend':'postgresql','database':name,'credentials_file':str(credentials),'files_root':str(target.parent/'uploads')})
    migrate_schema(target)
    return target

def migrate_schema(target):
    cfg=Config();cfg.set_main_option('script_location',str(ROOT/'backend/migrations'))
    cfg.attributes['database_url']=configuration(target)['url']
    # P3 spaces require explicit policy initialization, never an implicit P1/P2 upgrade.
    command.upgrade(cfg,'p2_0002')

def normalized(value):
    return value.hex() if isinstance(value,(bytes,memoryview)) else value
def canonical(rows):
    values=[list(map(normalized,row)) for row in rows]
    return hashlib.sha256(json.dumps(sorted(values,key=lambda x:json.dumps(x,ensure_ascii=False)),ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

def target_manifest(target):
    """Complete PG state fingerprint for safe promotion/recovery selection."""
    result={}
    with engine_for(str(Path(target).resolve())).connect() as c:
        c.exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        tables=c.exec_driver_sql("SELECT table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY table_name").scalars().all()
        for table in tables:
            rows=[[normalized(v) for v in r] for r in c.exec_driver_sql(f'SELECT * FROM "{table}"')]
            payload=json.dumps(sorted(rows,key=lambda x:json.dumps(x,default=str,ensure_ascii=False)),ensure_ascii=False,separators=(',',':'),default=str)
            result[table]={'count':len(rows),'sha256':hashlib.sha256(payload.encode()).hexdigest()}
    result['uploads']={p.name:sha(p) for p in (Path(target).parent/'uploads').iterdir() if p.is_file()}
    return result

def import_snapshot(target,source):
    from operation_lock import exclusive
    with exclusive(Path(target).parent/'.in-use.lock'):
        return _import_snapshot(target,source)

def _import_snapshot(target,source):
    source=Path(source);manifest=json.loads((source/'manifest.json').read_text('utf-8'))
    snapshot_id=sha(source/'manifest.json')
    for name in ['bjut.sqlite3','budget.sqlite3']:
        if sha(source/name)!=manifest[name]['sha256']:raise RuntimeError('Frozen SQLite checksum mismatch')
    for name,checksum in manifest['files'].items():
        if sha(source/name)!=checksum:raise RuntimeError('Frozen original checksum mismatch')
    # Copy originals first using verified bytes. A failed/import-interrupted run
    # can resume; existing different bytes are never overwritten.
    uploads=target.parent/'uploads';uploads.mkdir(exist_ok=True)
    for name,checksum in manifest['files'].items():
        destination=uploads/Path(name).name
        if destination.exists() and sha(destination)!=checksum:raise RuntimeError('Original conflict; target retained')
        if not destination.exists():shutil.copy2(source/name,destination)
    engine=engine_for(str(target.resolve()))
    with engine.connect() as c:
        previous=c.exec_driver_sql('SELECT snapshot_id FROM p1_migrations').all()
    if previous:
        if previous!=[(snapshot_id,)]:raise RuntimeError('Target already contains a different snapshot')
        # Verify first: ordinary re-execution must refuse any post-import writes.
        # Rebuild only the derived vector projection, never business rows/expiry.
        verification=verify(target,source,strict=True)
        conversion=convert_vectors(target)
        return {'status':'already_imported','snapshot_id':snapshot_id,'vectors':conversion,'verification':verification}
    with engine.begin() as c:
        c.exec_driver_sql('SELECT pg_advisory_xact_lock(6806192026)')
        previous=c.exec_driver_sql('SELECT snapshot_id FROM p1_migrations').all()
        if previous:
            if previous!=[(snapshot_id,)]:raise RuntimeError('Target already contains a different snapshot')
            return {'status':'already_imported','snapshot_id':snapshot_id,'verification':verify(target,source,strict=True)}
        for filename in ['bjut.sqlite3','budget.sqlite3']:
            for table in manifest[filename]['tables']:
                if c.exec_driver_sql(f'SELECT count(*) FROM "{table}"').scalar():raise RuntimeError('Nonempty target; merge refused')
        # Preserve imported revision counters exactly; resume equivalent triggers
        # before commit. FK checks remain enabled and deferred throughout import.
        c.exec_driver_sql('ALTER TABLE faq_sources DISABLE TRIGGER USER')
        for filename in ['bjut.sqlite3','budget.sqlite3']:
            with sqlite3.connect(source/filename) as old:
                for table in manifest[filename]['tables']:
                    columns=[r[1] for r in old.execute(f'PRAGMA table_info("{table}")')]
                    ordered=table in {'web_update_previews','file_update_previews','document_status_previews','faq_review_previews','rag_requests'}
                    rows=old.execute(f'SELECT '+('rowid,' if ordered else '')+','.join('"'+n+'"' for n in columns)+f' FROM "{table}" ORDER BY rowid').fetchall()
                    names=(['_row_order'] if ordered else [])+columns
                    statement=f'INSERT INTO "{table}"('+','.join('"'+n+'"' for n in names)+') VALUES('+','.join(['%s']*len(names))+')'
                    if rows:c.exec_driver_sql(statement,rows)
                    if table in ('documents','chunks','faqs') or ordered:
                        col='id' if table in ('documents','chunks','faqs') else '_row_order'
                        c.exec_driver_sql(f"SELECT setval(pg_get_serial_sequence('{table}','{col}'),COALESCE(MAX({col}),1),MAX({col}) IS NOT NULL) FROM {table}")
        c.exec_driver_sql('SET CONSTRAINTS ALL IMMEDIATE')
        c.exec_driver_sql('ALTER TABLE faq_sources ENABLE TRIGGER USER')
        c.exec_driver_sql('INSERT INTO p1_migrations(snapshot_id,manifest_json) VALUES(%s,%s)',(snapshot_id,json.dumps(manifest,ensure_ascii=False)))
    # Original paths are unchanged basenames, rooted at the new fixed directory.
    uploads=target.parent/'uploads';uploads.mkdir(exist_ok=True)
    for name,checksum in manifest['files'].items():
        destination=uploads/Path(name).name
        if destination.exists() and sha(destination)!=checksum:raise RuntimeError('Original conflict; target retained')
        if not destination.exists():shutil.copy2(source/name,destination)
    conversion=convert_vectors(target)
    return {'status':'imported','snapshot_id':snapshot_id,'vectors':conversion,'verification':verify(target,source,strict=True)}

def convert_vectors(target):
    from contextlib import closing
    valid=0;invalid=[]
    with closing(Connection(target)) as c,c:
        for row in c.execute('SELECT * FROM embedding_cache'):
            ns,kind,key,value,checksum=[row[k] for k in ['namespace','kind','cache_key','vector_json','checksum']]
            try:
                if digest([ns,kind,key,value])!=checksum:raise ValueError('checksum')
                model=json.loads(ns)
                if model[:3]!=['bailian-dense-v1','text-embedding-v4',1024]:raise ValueError('namespace')
                vector=unit_vector(json.loads(value),1024)
                save_vector(c,ns,kind,key,value,checksum,vector);valid+=1
            except ValueError as error:invalid.append({'namespace':ns,'kind':kind,'cache_key':key,'reason':str(error)})
    return {'valid_converted':valid,'invalid_preserved':invalid,'provider_requests':0}

def verify(target,source,strict=False):
    source=Path(source);manifest=json.loads((source/'manifest.json').read_text('utf-8'))
    result={};engine=engine_for(str(target.resolve()))
    with engine.connect() as c:
        for filename in ['bjut.sqlite3','budget.sqlite3']:
            with sqlite3.connect(source/filename) as old:
                for table in manifest[filename]['tables']:
                    columns=[r[1] for r in old.execute(f'PRAGMA table_info("{table}")')]
                    fields=','.join('"'+n+'"' for n in columns)
                    before=old.execute(f'SELECT {fields} FROM "{table}"').fetchall()
                    after=c.exec_driver_sql(f'SELECT {fields} FROM "{table}"').all()
                    result[table]={'source_count':len(before),'target_count':len(after),'source_sha256':canonical(before),'target_sha256':canonical(after),'equal':canonical(before)==canonical(after)}
    files={n:sha(target.parent/'uploads'/Path(n).name)==v for n,v in manifest['files'].items()}
    equal=all(x['equal'] for x in result.values()) and all(files.values())
    if strict and not equal:raise RuntimeError('Snapshot comparison failed')
    return {'all_equal':equal,'tables':result,'originals':files,'runtime':runtime_database(target)}

def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['create','import','verify','migrate']);p.add_argument('--name',default='bjut_p1_isolated');p.add_argument('--target',type=Path);p.add_argument('--source',type=Path)
    a=p.parse_args();target=a.target or create_target(a.name)
    if a.action=='create':print(target);return
    if a.action=='migrate':migrate_schema(target);print('Schema upgraded');return
    source=a.source or Path(json.loads((HOME/'frozen-source.json').read_text())['path'])
    result=import_snapshot(target,source) if a.action=='import' else verify(target,source,True)
    write_json(HOME/'evidence'/f'{a.action}-{target.parent.parent.name}.json',result)
    print(json.dumps({'status':result.get('status'),'all_equal':result.get('all_equal',result.get('verification',{}).get('all_equal')),'vectors':result.get('vectors')},ensure_ascii=False))
if __name__=='__main__':main()
