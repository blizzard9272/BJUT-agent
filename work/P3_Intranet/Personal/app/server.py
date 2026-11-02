"""P3.3-only FastAPI process over the verified personal PostgreSQL target."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import json
import os
import sys
import time
from datetime import datetime, timezone

HOME = Path(__file__).resolve().parents[1]
ROOT = HOME.parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(HOME / 'app'))
os.environ['BJUT_EMBEDDING_ENABLED'] = 'false'

runtime_path = HOME / 'runtime' / 'personal.json'
if not runtime_path.is_file():
    raise RuntimeError('personal_target_not_initialized')
runtime = json.loads(runtime_path.read_text('utf-8'))
budget_run_id = runtime.get('rag_budget_run_id')
if not isinstance(budget_run_id, str) or not budget_run_id.startswith('P33-'):
    raise RuntimeError('personal_budget_run_missing')
os.environ['BJUT_RAG_RUN_ID'] = budget_run_id
target = Path(runtime['target']).resolve()
run_dir = HOME / 'runs' / ('server-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
run_dir.mkdir(parents=True, exist_ok=True)

from local_network import install as install_network_guard
install_network_guard(run_dir / 'network.jsonl')

from personal_graph import install as install_personal_graph, bind_service
install_personal_graph()

from main import create_app
from p33_service import PersonalService
from p33_api import make_router

service = PersonalService(HOME, target)
bind_service(service)
runtime_info = {'release': 'P3.3', 'local_model_only': True,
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
                'portal_tools': True, 'portal_private_state': 'local_only',
                'retrieval_pipeline': {'version': 'p33-grounded-hybrid-v4',
                    'keyword': 'bm25plus', 'embedding': 'qwen3-embedding:0.6b',
                    'embedding_dimensions': 1024, 'fusion': 'rrf_document_k60',
                    'reranker': None, 'automatic_portal_collection': False,
                    'parent_read': 'whole_short_source_or_related_sections', 'answer_context_tokens': 8192,
                    'max_output_tokens': 1800, 'max_request_seconds': 300,
                    'generation_schema': 'bounded-citations-v1'}}
app = create_app(target, frontend_dist=Path(runtime['frontend_dist']), runtime_info=runtime_info)
app.include_router(make_router(service, target))
from asset_api import make_router as make_asset_router,install_read_guard
app.include_router(make_asset_router(service.assets))
install_read_guard(app,service.assets)
from conversation_api import install as install_conversations
install_conversations(app, target)
app.state.p33 = service


class PersonalHeaders:
    def __init__(self, application):
        self.application = application

    async def __call__(self, scope, receive, send):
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
        service.startup()
        try:
            yield
        finally:
            service.shutdown()


app.router.lifespan_context = personal_lifespan


def main():
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=int(runtime['port']), log_level='critical',
                access_log=False, server_header=False, date_header=False,
                timeout_graceful_shutdown=30)


if __name__ == '__main__':
    main()
