"""Local-only migration, version-bound consent administration and bounded indexing."""
import argparse,getpass,json,os,re,sys
from pathlib import Path
from uuid import uuid4
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

ROOT=Path(__file__).resolve().parents[2]

def load(file,expected,admin_file=None):
    cfg=json.loads(file.read_text('utf-8-sig'));runtime=json.loads(Path(cfg['BJUT_RUNTIME_FILE']).read_text('utf-8-sig'))
    target=Path(runtime['target']).resolve();descriptor=json.loads(target.read_text('utf-8-sig'))
    url=make_url(Path(descriptor['credentials_file']).read_text('utf-8-sig').strip())
    if url.host!='127.0.0.1' or url.database!=descriptor['database']:raise ValueError('target_route_mismatch')
    if admin_file:
        admin=make_url(admin_file.read_text('utf-8-sig').strip())
        if admin.host!=url.host or admin.port!=url.port:raise ValueError('admin_route_mismatch')
        url=admin.set(database=url.database,drivername='postgresql+psycopg')
    engine=create_engine(url)
    with engine.connect() as c:
        actual=str(c.exec_driver_sql('SELECT system_identifier FROM pg_control_system()').scalar_one())
        if actual!=expected:raise ValueError('database_identity_mismatch')
        if c.exec_driver_sql("SELECT to_regclass('public.p3_space')").scalar():
            row=c.exec_driver_sql('SELECT space_id,external_allowed FROM p3_space WHERE singleton=1').first()
            if row and (row[0]!=descriptor['space_id'] or row[1]):raise ValueError('space_identity_mismatch')
    return cfg,runtime,target,descriptor,engine,url

def audit(c,action,ref,policy=None,epoch=None,details=None):
    policy=policy or {}
    from security.cloud_embedding import authorization_hash
    c.exec_driver_sql('''INSERT INTO cloud_operator_audit(action,actor,approval_ref,batch_id,policy_hash,authorization_epoch,details_json)
        VALUES(%s,%s,%s,%s,%s,%s,%s)''',(action,getpass.getuser(),ref,policy.get('batch_id'),
        authorization_hash(policy) if policy else None,epoch,json.dumps(details or {},sort_keys=True)))

def migrate(engine,url,ref):
    from alembic.config import Config
    from alembic import command
    with engine.begin() as c:c.exec_driver_sql('CREATE EXTENSION IF NOT EXISTS vector')
    core=Config();core.set_main_option('script_location',str(ROOT/'backend/migrations'));core.attributes['database_url']=url
    command.upgrade(core,'p3_0004')
    cloud=Config();cloud.set_main_option('script_location',str(ROOT/'backend/migrations'))
    cloud.set_main_option('version_locations',str(ROOT/'backend/migrations/cloud_versions'))
    cloud.attributes.update(database_url=url,version_table='cloud_alembic_version')
    command.upgrade(cloud,'cloud_0001')
    with engine.begin() as c:audit(c,'migrate',ref)

def plan(engine,target,descriptor,template,manifest,output):
    if output.exists():raise ValueError('new_policy_output_required')
    p=json.loads(template.read_text('utf-8'));m=json.loads(manifest.read_text('utf-8'))
    scope=m.get('material_scope','named')
    if scope not in ('named','library'):raise ValueError('manifest_scope_invalid')
    if m['space_id']!=descriptor['space_id']:raise ValueError('manifest_space_mismatch')
    if scope=='named' and not m.get('documents'):raise ValueError('manifest_documents_required')
    enabled_documents=None
    with engine.connect() as c:
        c.exec_driver_sql('SET TRANSACTION READ ONLY')
        revision=c.exec_driver_sql('SELECT revision FROM p3_space WHERE singleton=1').scalar_one()
        marker=c.exec_driver_sql('SELECT nonce FROM p34_cloud_target WHERE singleton=1').first() if c.exec_driver_sql("SELECT to_regclass('public.p34_cloud_target')").scalar() else None
        documents={str(r['id']):r['content_fingerprint'] for r in (m.get('documents') or [])}
        for ident,h in documents.items():
            row=c.exec_driver_sql('SELECT content_fingerprint,enabled FROM documents WHERE id=%s',(int(ident),)).first()
            if not row or row[0]!=h or not row[1]:raise ValueError('manifest_version_mismatch')
        if scope=='library':
            # The library scope needs no per-document manifest; only the space
            # identity is pinned. Record the size so approval can price it.
            enabled_documents=c.exec_driver_sql('SELECT count(*) FROM documents WHERE enabled=1').scalar_one()
    p.update(version=3 if scope=='library' else 2,material_scope=scope,deployment='managed_local',target=str(target),
        space_id=descriptor['space_id'],
        policy_revision=revision,nonce=marker[0] if marker else uuid4().hex,batch_id='CLOUD-DAILY-'+uuid4().hex,
        data_class='explicit_authorized',documents=documents)
    from security.cloud_scope import validate_policy_shape
    validate_policy_shape(p,target,managed=True)
    output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(p,ensure_ascii=False,indent=2),encoding='utf-8')
    return {'approved':False,'policy_file':str(output),'material_scope':scope,
            'documents':documents,'scope_documents':enabled_documents,
            'purposes':p['purposes'],'batch_limits':p['batch_limits'],'max_calls':p['max_calls']}

def issue(engine,target,descriptor,policy_path,ref):
    from security.cloud_embedding import authorization_hash
    p=json.loads(policy_path.read_text('utf-8'))
    version,scope=p.get('version'),p.get('material_scope','named')
    if (version not in (2,3) or scope not in ('named','library') or (version==2 and scope!='named')
        or p.get('deployment')!='managed_local' or Path(p['target']).resolve()!=target
        or p['space_id']!=descriptor['space_id']):raise ValueError('managed_policy_identity_required')
    if scope=='named' and not p.get('documents'):raise ValueError('managed_policy_identity_required')
    # Validate current content before registration/approval. No model or attachment text is printed.
    with engine.begin() as c:
        if c.exec_driver_sql('SELECT version_num FROM cloud_alembic_version').scalar_one()!='cloud_0001':raise ValueError('cloud_migration_required')
        scope_row=c.exec_driver_sql('SELECT space_id,revision,external_allowed FROM p3_space WHERE singleton=1 FOR UPDATE').one()
        if scope_row[0]!=p['space_id'] or scope_row[1]!=p['policy_revision'] or scope_row[2]:raise ValueError('policy_revision_mismatch')
        c.exec_driver_sql('SELECT pg_advisory_xact_lock(6806192027)')
        # A library batch pins the space, not per-document fingerprints: sources
        # are version-checked at each read, so no manifest can go stale here.
        for ident,fingerprint in (p['documents'] if scope=='named' else {}).items():
            row=c.exec_driver_sql('SELECT content_fingerprint,enabled FROM documents WHERE id=%s',(int(ident),)).first()
            if not row or not row[1] or row[0]!=fingerprint:raise ValueError('document_version_mismatch')
        scope_documents=(c.exec_driver_sql('SELECT count(*) FROM documents WHERE enabled=1').scalar_one()
                         if scope=='library' else len(p['documents']))
        marker=c.exec_driver_sql('SELECT nonce FROM p34_cloud_target WHERE singleton=1').first()
        if marker and marker[0]!=p['nonce']:raise ValueError('nonce_mismatch')
        if not marker:c.exec_driver_sql('INSERT INTO p34_cloud_target VALUES(1,%s)',(p['nonce'],))
        registration=(str(target),p['space_id'],p['nonce'],str(policy_path.resolve()))
        old=c.exec_driver_sql('SELECT target_path,space_id,nonce,policy_path FROM cloud_deployment_registration WHERE singleton=1').first()
        if old and tuple(old)!=registration:raise ValueError('deployment_registration_mismatch')
        if not old:c.exec_driver_sql('INSERT INTO cloud_deployment_registration VALUES(1,%s,%s,%s,%s)',registration)
        # Full existing configuration validation, including endpoints, purposes and limits,
        # happens before the approval transaction commits.
        from security.cloud_scope import validate_policy_shape
        validate_policy_shape(p,target,managed=True)
        c.exec_driver_sql('''INSERT INTO cloud_batch_authorizations(batch_id,policy_hash,approved) VALUES(%s,%s,true)
            ON CONFLICT(batch_id) DO UPDATE SET policy_hash=excluded.policy_hash,approved=true''',(p['batch_id'],authorization_hash(p)))
        epoch=c.exec_driver_sql('SELECT authorization_epoch FROM cloud_batch_authorizations WHERE batch_id=%s',(p['batch_id'],)).scalar_one()
        audit(c,'issue',ref,p,epoch,{'documents':p['documents'],'purposes':p['purposes'],'limits':p['batch_limits'],'max_model_requests':p['max_calls']})
    return {'approved':True,'batch_id':p['batch_id'],'authorization_epoch':epoch,'documents':len(p['documents'])}

def revoke(engine,policy_path,ref):
    p=json.loads(policy_path.read_text('utf-8'))
    with engine.begin() as c:
        row=c.exec_driver_sql('UPDATE cloud_batch_authorizations SET approved=false WHERE batch_id=%s RETURNING authorization_epoch',(p['batch_id'],)).first()
        if not row:raise ValueError('unknown_batch')
        audit(c,'revoke',ref,p,row[0])
    return {'approved':False,'authorization_epoch':row[0]}

def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['plan','migrate','issue','show','revoke','index'])
    parser.add_argument('--config',type=Path,required=True);parser.add_argument('--expect-system-id',required=True)
    parser.add_argument('--policy',type=Path);parser.add_argument('--approval-ref');parser.add_argument('--admin-file',type=Path)
    parser.add_argument('--template',type=Path);parser.add_argument('--manifest',type=Path);parser.add_argument('--output',type=Path)
    parser.add_argument('--max-batches',type=int,default=1);a=parser.parse_args()
    if a.action not in ('show','plan') and (not a.approval_ref or not re.fullmatch(r'[A-Z][A-Z0-9_-]{0,95}',a.approval_ref)):raise ValueError('approval_reference_required')
    cfg,runtime,target,descriptor,engine,url=load(a.config,a.expect_system_id,a.admin_file)
    path=(a.policy or Path(cfg.get('BJUT_CLOUD_POLICY_FILE',''))).resolve()
    if a.action=='plan':
        if not all((a.template,a.manifest,a.output)):raise ValueError('template_manifest_output_required')
        result=plan(engine,target,descriptor,a.template,a.manifest,a.output)
    elif a.action=='migrate':
        migrate(engine,url,a.approval_ref)
        app_role=make_url(Path(descriptor['credentials_file']).read_text('utf-8-sig').strip()).username
        role=engine.dialect.identifier_preparer.quote(app_role)
        with engine.begin() as c:
            for table in ('cloud_alembic_version','p34_cloud_target','p34_cloud_requests','cloud_batch_authorizations',
                          'cloud_request_grants','cloud_embedding_attempts','cloud_deployment_registration','cloud_operator_audit'):
                c.exec_driver_sql(f'GRANT SELECT ON {table} TO {role}')
            for table in ('p34_cloud_requests','cloud_request_grants','cloud_embedding_attempts','cloud_operator_audit'):
                c.exec_driver_sql(f'GRANT INSERT ON {table} TO {role}')
            c.exec_driver_sql(f'GRANT UPDATE ON cloud_batch_authorizations TO {role}')
            c.exec_driver_sql(f'GRANT UPDATE (policy_hash,authorization_epoch) ON cloud_request_grants TO {role}')
            c.exec_driver_sql(f'GRANT USAGE,SELECT ON SEQUENCE cloud_operator_audit_id_seq TO {role}')
        result={'cloud_schema':'cloud_0001','default_approved':False}
    elif a.action=='issue':
        try:result=issue(engine,target,descriptor,path,a.approval_ref)
        except Exception:
            with engine.begin() as c:audit(c,'issue_denied',a.approval_ref,details={'reason':'policy_validation_or_registration_failed'})
            raise
    elif a.action=='revoke':result=revoke(engine,path,a.approval_ref)
    elif a.action=='show':
        with engine.connect() as c:
            result={'authorizations':[dict(r) for r in c.exec_driver_sql('SELECT * FROM cloud_batch_authorizations ORDER BY batch_id').mappings()],
                'operator_audit':[dict(r) for r in c.exec_driver_sql('SELECT * FROM cloud_operator_audit ORDER BY id').mappings()],
                'ledger':[dict(r) for r in c.exec_driver_sql('SELECT provider,status,count(*) n FROM rag_requests GROUP BY 1,2').mappings()]}
    else:
        if not 1<=a.max_batches<=10:raise ValueError('bounded_index_required')
        os.environ.update(cfg)
        budget_run_id=runtime.get('rag_budget_run_id')
        if not isinstance(budget_run_id,str) or not budget_run_id.startswith('P33-'):
            raise ValueError('personal_budget_run_missing')
        os.environ['BJUT_RAG_RUN_ID']=budget_run_id
        from retrieval.cloud_retrieval import prepare_index
        p=json.loads(path.read_text(encoding='utf-8-sig'))
        with engine.begin() as c:audit(c,'index_start',a.approval_ref,p,details={'max_batches':a.max_batches})
        try:result=prepare_index(target,max_batches=a.max_batches)
        except Exception:
            with engine.begin() as c:audit(c,'index_failed',a.approval_ref,p,details={'reason':'index_did_not_complete'})
            raise
        with engine.begin() as c:audit(c,'index',a.approval_ref,json.loads(path.read_text(encoding='utf-8-sig')),details=result)
    print(json.dumps(result,ensure_ascii=False,default=str))

if __name__=='__main__':
    try:main()
    except Exception as error:
        # Never print a raw database/DSN/provider error containing local credentials.
        candidate=getattr(error,'code',None) or (str(error) if isinstance(error,ValueError) else '')
        code=candidate if re.fullmatch(r'[a-z_]{1,96}',candidate) else type(error).__name__
        print(json.dumps({'error_code':code}));raise SystemExit(1)
