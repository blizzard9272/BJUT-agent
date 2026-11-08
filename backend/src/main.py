"""Canonical personal backend composition; all deployment paths are explicit."""
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import json
from core.paths import Paths
from core.version import product_version

def create_app():
    paths=Paths.load()
    version=product_version(paths.version_file)
    build=json.loads((paths.frontend/'build-info.json').read_text('utf-8'))
    if build.get('version')!=version:
        raise RuntimeError('frontend_product_version_mismatch')
    os.environ['BJUT_EMBEDDING_ENABLED'] = 'false'

    runtime = paths.runtime
    budget_run_id = runtime.get('rag_budget_run_id')
    if not isinstance(budget_run_id, str) or not budget_run_id.startswith('P33-'):
        raise RuntimeError('personal_budget_run_missing')
    os.environ['BJUT_RAG_RUN_ID'] = budget_run_id
    target = Path(runtime['target']).resolve()
    cloud_mode = runtime.get('generation_mode', 'local') == 'cloud'
    if runtime.get('generation_mode', 'local') not in {'local', 'cloud'}:
        raise RuntimeError('generation_mode_invalid')
    from security.cloud_scope import configuration, settings
    cloud = configuration(target)
    if bool(cloud) != cloud_mode:
        raise RuntimeError('generation_mode_policy_mismatch')
    cloud_settings = settings(target) if cloud_mode else None
    from security.portal_runtime import configuration as portal_configuration
    portal_access=portal_configuration(runtime,cloud_mode=cloud_mode)
    run_dir = paths.state / 'runs' / ('server-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    run_dir.mkdir(parents=True, exist_ok=True)

    from security.personal_network import install as install_network_guard
    from persistence.postgres_store import configuration
    from sqlalchemy.engine import make_url
    database = configuration(target)
    url = make_url(database['url'])
    if url.host != '127.0.0.1' or url.database != database['database']:
        raise RuntimeError('personal_database_route_mismatch')
    from core.paths import collector_ports
    install_network_guard(run_dir / 'network.jsonl', database_port=url.port or 5432, collector_port=collector_ports()[0],
        cloud_endpoint=cloud_settings.base_url if cloud_mode else None,
        embedding_endpoint=(cloud['embedding']['base_url']+'/services/embeddings/text-embedding/text-embedding'
                            if cloud and cloud.get('embedding') else None),portal_enabled=portal_access['enabled'])

    from agent.personal_graph import install as install_personal_graph, bind_service
    install_personal_graph()

    from api.application import create_app as shared_app
    from ingestion.p33_service import PersonalService
    from api.p33_api import make_router

    service = PersonalService(paths.state, target)
    bind_service(service)
    runtime_info = {'release': version, 'version':version, 'frontend_version':build['version'], 'local_model_only': True,
                    'attachment_management': {'schema_version': 2, 'versioned_originals': True,
                        'parent_notice_binding': True, 'positioned_citations': True, 'inline_images': True,
                        'formats': ['pdf','doc','docx','xls','xlsx','jpg','jpeg','png','html_table','txt','md'],
                        'ocr': 'local_cpu', 'maximum_original_bytes': 33554432, 'maximum_parse_bytes': 5242880,
                        'destination_approval': 'explicit_exact_destination'},
                    'processing_management': {'version': 1, 'historical_backfill': True, 'recovery': 'single_bounded_task'},
                    'conversation_management': {'version': 2, 'history': 'postgresql',
                        'context': 'bounded_discussion_state', 'state_schema': 1,
                        'intent_contract': 2, 'topic_neutral_routing': True,
                        'answer_contract': 3,
                        'context_max_bytes': 2400, 'request_context': 'immutable_snapshot'},
                    'external_allowed': False, 'embedding_provider_calls': False,
                    'portal_tools': portal_access['enabled'], 'portal_private_state': 'local_only',
                    'retrieval_pipeline': {'version': 'p33-grounded-hybrid-v4',
                        'keyword': 'bm25plus', 'embedding': 'qwen3-embedding:0.6b',
                        'embedding_dimensions': 1024, 'fusion': 'rrf_document_k60',
                        'reranker': None, 'automatic_portal_collection': False,
                        'parent_read': 'whole_short_source_or_related_sections', 'answer_context_tokens': 8192,
                        'max_output_tokens': 1800, 'max_request_seconds': 300,
                        'generation_schema': 'bounded-citations-v1'}}
    runtime_info['portal_access']=portal_access
    runtime_info['portal_collection_enabled']=portal_access['enabled']
    app = shared_app(target, frontend_dist=paths.frontend, runtime_info=runtime_info)
    if cloud_mode:
        runtime_info.update(generation_mode='cloud', model=cloud_settings.model, local_model_only=False,
                            portal_tools=False, cloud_scope='explicit_authorized' if cloud.get('deployment')=='managed_local' else 'public_synthetic_only')
        runtime_info['portal_access']=portal_access
        runtime_info['portal_collection_enabled']=portal_access['enabled']
        runtime_info['cloud_processing']='explicit_content_consent_only'
        runtime_info['retrieval_pipeline'].update(keyword='bm25plus', embedding=None,
            version='cloud-approved-bm25-v1', max_output_tokens=900, answer_context_tokens=None,
            max_payload_bytes=60000, request_timeout_seconds=cloud.get('request_timeout_seconds',30))
        if cloud.get('embedding'):
            from security.cloud_embedding import settings_for as embedding_settings
            embedding_settings(target)  # Configuration only; never an automatic cloud probe/rebuild.
            runtime_info.update(embedding_provider_calls=True,cloud_batch_id=cloud['batch_id'])
            runtime_info['retrieval_pipeline'].update(version='cloud-hybrid-v1',embedding=cloud['embedding']['model'],
                embedding_dimensions=cloud['embedding']['dimensions'],retrieval_mode=cloud.get('retrieval_mode','hybrid'))
    app.version=version
    if cloud_mode:
        from fastapi import Header, HTTPException
        import hmac, secrets, signal, threading
        control_token = paths.state / 'private' / 'collector.token'
        control_token.parent.mkdir(parents=True, exist_ok=True)
        if not control_token.exists():
            control_token.write_text(secrets.token_urlsafe(48), encoding='ascii')

        @app.post('/api/p33/control/shutdown', include_in_schema=False)
        def cloud_shutdown(token: str | None = Header(default=None, alias='X-P33-Control-Token')):
            if not token or not hmac.compare_digest(token, control_token.read_text('ascii').strip()):
                raise HTTPException(status_code=403, detail={'code':'control_denied'})
            threading.Timer(.25, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()
            return {'stopping': True}
    app.include_router(make_router(service, target))
    from api.asset_api import make_router as make_asset_router, install_read_guard
    app.include_router(make_asset_router(service.assets))
    install_read_guard(app,service.assets)
    from api.conversation_api import install as install_conversations
    install_conversations(app, target)
    app.state.p33 = service


    class PersonalHeaders:
        def __init__(self, application):
            self.application = application

        async def __call__(self, scope, receive, send):
            if cloud_mode and not portal_access['enabled'] and scope['type'] == 'http':
                path = scope.get('path', '')
                # This batch is a fixed, reviewed corpus; no capture/import/consent writes.
                permitted_write = path in {'/api/agent/ask', '/api/agent/requests', '/api/p33/conversations/requests', '/api/p33/control/shutdown'}
                if scope['method'] not in {'GET','HEAD','OPTIONS'} and not permitted_write and not path.startswith('/api/p33/conversations/'):
                    from starlette.responses import JSONResponse
                    return await JSONResponse({'detail':{'code':'cloud_scope_denied','message':'隔离云试用仅允许本批次资料问答。'}},status_code=403)(scope,receive,send)
            async def secure_send(message):
                if scope['type'] == 'http' and message['type'] == 'http.response.start':
                    headers = list(message.get('headers', []))
                    headers.extend([
                        (b'content-security-policy', b"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"),
                        (b'x-content-type-options', b'nosniff'), (b'x-frame-options', b'DENY'),
                        (b'referrer-policy', b'no-referrer'), (b'cache-control', b'no-store'),
                        (b'permissions-policy', b'camera=(), microphone=(), geolocation=(), payment=()'),
                    ])
                    message['headers'] = headers
                await send(message)
            await self.application(scope, receive, secure_send)


    app.add_middleware(PersonalHeaders)
    original_lifespan = app.router.lifespan_context


    @asynccontextmanager
    async def personal_lifespan(application):
        async with original_lifespan(application):
            if cloud_mode and not portal_access['enabled']:
                service.ensure_index()
            else:
                service.startup(manage_collector=portal_access['manage_process'],automatic_sync=portal_access['automatic_sync'])
            try:
                yield
            finally:
                if cloud_mode and not portal_access['enabled']:
                    service.assets.close()
                else:
                    service.shutdown()


    app.router.lifespan_context = personal_lifespan

    return app

def main():
    import uvicorn
    paths=Paths.load()
    uvicorn.run(create_app(), host="127.0.0.1", port=int(paths.runtime["port"]), log_level="warning", access_log=False, server_header=False, date_header=False, timeout_graceful_shutdown=30)

if __name__=="__main__":
    main()
