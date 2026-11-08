"""Local source audit/snapshot. Never imports or starts the application."""
from __future__ import annotations
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from uuid import uuid4
import zipfile

ROOT = Path(__file__).resolve().parents[2]
RELEASES = ROOT / 'var/releases/source-audit'
REQUIRED = {
    'backend/migrations/cloud_versions/cloud_0001.py', 'scripts/ops/cloud_admin.py',
    'scripts/ops/verify_backup_restore.py', 'backend/tests/cloud_managed_mock.py',
    'backend/tests/cloud_managed_check.py', 'backend/tests/test_cloud_managed_admin.py',
    'services/portal-collector/src/runtime-budget.mjs', 'services/portal-collector/tests/runtime-budget.test.mjs',
    'scripts/ops/read_only_inventory.py', 'scripts/setup/install_backend.py',
    'backend/tests/deployment_rehearsal.py', 'backend/tests/deployment_mock_server.py',
    'backend/tests/test_deployment_slots.py',
    '.gitignore', 'README.md', 'VERSION', 'CHANGELOG.md', 'backend/.env.example',
    'backend/src/main.py', 'backend/src/integrations/local_model.py', 'backend/src/agent/rag_graph.py',
    'backend/src/integrations/rag_langchain.py', 'backend/pyproject.toml', 'backend/requirements.txt', 'backend/requirements.lock.txt',
    'backend/migrations/env.py', 'frontend/package-lock.json', 'scripts/ops/p1_demo.py',
    'scripts/ops/p1_database.py', 'scripts/ops/ollama_local.py', 'work/P3_Intranet/seed_simulated.py',
    'scripts/ops/wsl_egress_probe.py',
    'backend/src/core/paths.py', 'backend/src/core/launcher.py',
    'backend/src/ingestion/p33_service.py', 'backend/src/persistence/portal_store.py',
    'services/portal-collector/src/collector.mjs',
    'services/portal-collector/package-lock.json',
    'frontend/package-lock.json',
    'frontend/src/components/PortalWorkspace.vue',
    'scripts/dev/backend.ps1',
    'scripts/setup/parser.ps1',
    'services/document-parser/requirements.lock.txt',
    'services/document-parser/office-runtime.example.json',
    'docs/SETUP.md', 'docs/ARCHITECTURE.md', 'docs/VERSION_CONTROL.md',
    'docs/releases/v0.1.0.md', 'scripts/release/archive_source.py',
} | {f'backend/migrations/versions/{v}.py' for v in ('p1_0001', 'p2_0002', 'p3_0003', 'p3_0004')}
REQUIRED |= {'backend/tests/stage2_browser_check.mjs', 'backend/tests/stage2_collector_check.py', 'scripts/ops/wsl_egress_probe.py', 'services/portal-collector/tests/fixtures/preload.mjs', 'backend/tests/stage2_acceptance.py', 'backend/tests/stage2_parser_fixtures.py', 'backend/tests/test_stage2_layout.py'}
REQUIRED |= {
    'backend/src/agent/__init__.py',
    'backend/src/agent/answer_task.py',
    'backend/src/agent/grounded_qa.py',
    'backend/src/agent/personal_graph.py',
    'backend/src/agent/qa.py',
    'backend/src/agent/query_analysis.py',
    'backend/src/agent/rag_agent.py',
    'backend/src/agent/rag_graph.py',
    'backend/src/agent/rag_state.py',
    'backend/src/agent/rag_steps.py',
    'backend/src/agent/section_read.py',
    'backend/src/agent/summary_service.py',
    'backend/src/api/__init__.py',
    'backend/src/api/application.py',
    'backend/src/api/asset_api.py',
    'backend/src/api/conversation_api.py',
    'backend/src/api/p33_api.py',
    'backend/src/conversations/__init__.py',
    'backend/src/conversations/conversation_intent.py',
    'backend/src/conversations/conversation_memory.py',
    'backend/src/core/__init__.py',
    'backend/src/core/launcher.py',
    'backend/src/core/paths.py',
    'backend/src/core/process_identity.py',
    'backend/src/core/version.py',
    'backend/src/documents/__init__.py',
    'backend/src/documents/asset_boundary.py',
    'backend/src/documents/asset_policy.py',
    'backend/src/documents/asset_service.py',
    'backend/src/documents/document_status.py',
    'backend/src/documents/file_documents.py',
    'backend/src/documents/pdf_documents.py',
    'backend/src/ingestion/__init__.py',
    'backend/src/ingestion/daily_update.py',
    'backend/src/ingestion/file_import.py',
    'backend/src/ingestion/file_update.py',
    'backend/src/ingestion/ingestion.py',
    'backend/src/ingestion/p33_service.py',
    'backend/src/ingestion/portal_categories.py',
    'backend/src/ingestion/processing_service.py',
    'backend/src/ingestion/sync_journal.py',
    'backend/src/ingestion/web_import.py',
    'backend/src/ingestion/web_update.py',
    'backend/src/integrations/__init__.py',
    'backend/src/integrations/collector_runtime.py',
    'backend/src/integrations/embedding_client.py',
    'backend/src/integrations/llm_client.py',
    'backend/src/integrations/local_model.py',
    'backend/src/integrations/local_retrieval.py',
    'backend/src/integrations/portal_client.py',
    'backend/src/integrations/rag_langchain.py',
    'backend/src/integrations/reranker_runtime.py',
    'backend/src/main.py',
    'backend/src/parsing/__init__.py',
    'backend/src/parsing/asset_parser.py',
    'backend/src/persistence/__init__.py',
    'backend/src/persistence/asset_store.py',
    'backend/src/persistence/conversation_store.py',
    'backend/src/persistence/m62_budget.py',
    'backend/src/persistence/portal_store.py',
    'backend/src/persistence/postgres_store.py',
    'backend/src/persistence/postgres_vectors.py',
    'backend/src/persistence/processing_store.py',
    'backend/src/persistence/rag_budget.py',
    'backend/src/persistence/storage.py',
    'backend/src/retrieval/__init__.py',
    'backend/src/retrieval/asset_index.py',
    'backend/src/retrieval/hybrid_search.py',
    'backend/src/retrieval/search.py',
    'backend/src/retrieval/vector_cache.py',
    'backend/src/security/__init__.py',
    'backend/src/security/data_domains.py',
    'backend/src/security/model_network.py',
    'backend/src/security/personal_network.py',
    'backend/src/security/portal_security.py',
    'backend/src/security/rag_consent.py',
}
REQUIRED |= {'scripts/project.ps1','scripts/setup/project.ps1','scripts/ops/asset_backup.py','services/document-parser/src/worker.py','services/portal-collector/package.json','configs/deployment.example.json'}
REQUIRED |= {'backend/src/security/cloud_embedding.py','backend/src/retrieval/cloud_retrieval.py',
             'backend/tests/test_cloud_embedding.py','backend/tests/cloud_retrieval_check.py',
             'backend/tests/fixtures/cloud_retrieval.json'}
REQUIRED |= {'scripts/ops/cloud_daily_consent_schema.py','backend/tests/synthetic_cloud_provider.py',
             'backend/tests/cloud_closure_server.py','backend/tests/cloud_closure_check.py',
             'backend/tests/cloud_closure_audit.py','backend/tests/cloud_closure_db_restart.py',
             'backend/tests/test_cloud_index_batches.py'}
REQUIRED |= {'backend/src/security/portal_runtime.py','backend/src/security/credential_payload.py',
             'backend/tests/test_portal_cloud_separation.py','backend/tests/portal_cloud_check.py',
             'backend/tests/portal_cloud_server.py','backend/tests/portal_simulated_bridge.py',
             'backend/tests/portal_cloud_audit.py','backend/tests/portal_cloud_live_check.py',
             'backend/tests/portal_cloud_restart.py'}
REQUIRED |= {'services/document-parser/src/worker.py', 'services/portal-collector/src/notice-list-shape.mjs', 'services/portal-collector/tests/gap-policy.test.mjs', 'services/portal-collector/src/coverage_policy.mjs', 'scripts/ops/demo_data.py', 'scripts/ops/demo.py', 'scripts/ops/rag_serve.py', 'services/portal-collector/tests/proxy-protocol.test.mjs', 'scripts/ops/p1_serve.py', 'scripts/ops/upgrade_assets.py', 'services/portal-collector/tests/host-resolver-policy.test.mjs', 'services/portal-collector/tests/recovery-locator.test.mjs', 'scripts/ops/p2_database.py', 'services/portal-collector/tests/date-policy.test.mjs', 'services/portal-collector/src/destination-policy.mjs', 'services/portal-collector/src/collector.mjs', 'services/portal-collector/package-lock.json', 'services/portal-collector/src/portal-categories.mjs', 'services/portal-collector/src/notice-batch.mjs', 'services/portal-collector/package.json', 'services/portal-collector/tests/coverage-policy.test.mjs', 'services/document-parser/requirements.lock.txt', 'services/portal-collector/src/page-binding.mjs', 'scripts/ops/upgrade_conversations.py', 'scripts/ops/p1_demo.py', 'services/document-parser/office-runtime.example.json', 'services/portal-collector/src/category-adapter.mjs', 'services/portal-collector/src/date-policy.mjs', 'services/portal-collector/tests/demonstrated-entry-flow.test.mjs', 'scripts/ops/serve_demo.py', 'services/portal-collector/src/host-resolver-policy.mjs', 'services/portal-collector/tests/notice-batch.test.mjs', 'services/portal-collector/src/script-notice-entry.mjs', 'services/portal-collector/tests/script-notice-entry.test.mjs', 'services/portal-collector/src/recovery-locator.mjs', 'scripts/ops/p3_database.py', 'scripts/ops/p33_setup_retrieval_models.py', 'scripts/release/archive_source.py', 'services/portal-collector/src/gap-policy.mjs', 'scripts/ops/p1_database.py', 'services/portal-collector/tests/demonstrated-entry.test.mjs', 'services/portal-collector/src/element-pagination.mjs', 'services/portal-collector/tests/destination-policy.test.mjs', 'services/portal-collector/tests/category-source.test.mjs', 'services/portal-collector/tests/failure-policy.test.mjs', 'services/portal-collector/tests/notice-list-shape.test.mjs', 'scripts/ops/p3_demo.py', 'scripts/ops/rag_demo.py', 'services/portal-collector/tests/page-binding.test.mjs', 'scripts/ops/ollama_local.py', 'scripts/ops/p1_restore.py', 'scripts/ops/asset_backup.py', 'services/portal-collector/src/demonstrated-entry.mjs', 'services/portal-collector/src/category-source.mjs', 'services/portal-collector/src/proxy-protocol.mjs', 'services/portal-collector/src/content-assets.mjs', 'scripts/ops/p33_target_init.py', 'scripts/ops/upgrade_processing.py', 'services/portal-collector/tests/category-adapter.test.mjs', 'services/portal-collector/tests/content-assets.test.mjs', 'services/portal-collector/src/failure-policy.mjs', 'services/portal-collector/tests/element-pagination.test.mjs'}
RETIRED_SOURCE_PATHS = {
    'work/P3_Intranet/Personal/frontend/public/assets/samples/公开资料示例.txt',
    'work/P3_Intranet/Personal/frontend/public/assets/svg/bjut-seal-white.svg',
    'work/P3_Intranet/Personal/frontend/public/assets/svg/bjut-seal.svg',
    'work/P3_Intranet/Personal/frontend/public/assets/svg/bjut-wordmark-white.svg',
    'work/P3_Intranet/Personal/frontend/public/assets/svg/bjut-wordmark.svg',
    'work/P3_Intranet/Personal/frontend/public/assets/svg/icons.svg',
    'work/P3_Intranet/Personal/frontend/public/assets/svg/user-avatar.svg',
    'work/P3_Intranet/Personal/frontend/src/App.vue',
    'work/P3_Intranet/Personal/frontend/src/answerPresentation.js',
    'work/P3_Intranet/Personal/frontend/src/api.js',
    'work/P3_Intranet/Personal/frontend/src/components/AnswerAssetImages.vue',
    'work/P3_Intranet/Personal/frontend/src/components/AppIcon.vue',
    'work/P3_Intranet/Personal/frontend/src/components/AppNavigation.vue',
    'work/P3_Intranet/Personal/frontend/src/components/AttachmentEvidence.vue',
    'work/P3_Intranet/Personal/frontend/src/components/AttachmentWorkspace.vue',
    'work/P3_Intranet/Personal/frontend/src/components/ChatWorkspace.vue',
    'work/P3_Intranet/Personal/frontend/src/components/ConversationDialog.vue',
    'work/P3_Intranet/Personal/frontend/src/components/ConversationPreview.vue',
    'work/P3_Intranet/Personal/frontend/src/components/DocumentStatus.vue',
    'work/P3_Intranet/Personal/frontend/src/components/FaqPanel.vue',
    'work/P3_Intranet/Personal/frontend/src/components/FaqWorkspace.vue',
    'work/P3_Intranet/Personal/frontend/src/components/ImportArticle.vue',
    'work/P3_Intranet/Personal/frontend/src/components/MarkdownContent.vue',
    'work/P3_Intranet/Personal/frontend/src/components/MaterialsWorkspace.vue',
    'work/P3_Intranet/Personal/frontend/src/components/PdfPages.vue',
    'work/P3_Intranet/Personal/frontend/src/components/PortalWorkspace.vue',
    'work/P3_Intranet/Personal/frontend/src/components/ProcessingIssues.vue',
    'work/P3_Intranet/Personal/frontend/src/components/QuestionComposer.vue',
    'work/P3_Intranet/Personal/frontend/src/components/ReplaceFile.vue',
    'work/P3_Intranet/Personal/frontend/src/components/SourceAttachment.vue',
    'work/P3_Intranet/Personal/frontend/src/components/SourcePanel.vue',
    'work/P3_Intranet/Personal/frontend/src/components/UnreadAttachments.vue',
    'work/P3_Intranet/Personal/frontend/src/components/UpdateDocument.vue',
    'work/P3_Intranet/Personal/frontend/src/components/UploadDocument.vue',
    'work/P3_Intranet/Personal/frontend/src/components/WorkspaceSubnav.vue',
    'work/P3_Intranet/Personal/frontend/src/conversations.js',
    'work/P3_Intranet/Personal/frontend/src/fixtures.js',
    'work/P3_Intranet/Personal/frontend/src/main.js',
    'work/P3_Intranet/Personal/frontend/src/markdown.js',
    'work/P3_Intranet/Personal/frontend/src/processingFeedback.js',
    'work/P3_Intranet/Personal/frontend/src/styles/app.css',
    'work/P3_Intranet/Personal/frontend/src/styles/prototype.css',
    'work/P3_Intranet/Personal/portal/category-adapter.mjs',
    'work/P3_Intranet/Personal/portal/category-adapter.test.mjs',
    'work/P3_Intranet/Personal/portal/category-source.mjs',
    'work/P3_Intranet/Personal/portal/category-source.test.mjs',
    'work/P3_Intranet/Personal/portal/content-assets.mjs',
    'work/P3_Intranet/Personal/portal/content-assets.test.mjs',
    'work/P3_Intranet/Personal/portal/coverage-policy.test.mjs',
    'work/P3_Intranet/Personal/portal/coverage_policy.mjs',
    'work/P3_Intranet/Personal/portal/date-policy.mjs',
    'work/P3_Intranet/Personal/portal/date-policy.test.mjs',
    'work/P3_Intranet/Personal/portal/demonstrated-entry-flow.test.mjs',
    'work/P3_Intranet/Personal/portal/demonstrated-entry.mjs',
    'work/P3_Intranet/Personal/portal/demonstrated-entry.test.mjs',
    'work/P3_Intranet/Personal/portal/destination-policy.mjs',
    'work/P3_Intranet/Personal/portal/destination-policy.test.mjs',
    'work/P3_Intranet/Personal/portal/element-pagination.mjs',
    'work/P3_Intranet/Personal/portal/element-pagination.test.mjs',
    'work/P3_Intranet/Personal/portal/failure-policy.mjs',
    'work/P3_Intranet/Personal/portal/failure-policy.test.mjs',
    'work/P3_Intranet/Personal/portal/gap-policy.mjs',
    'work/P3_Intranet/Personal/portal/gap-policy.test.mjs',
    'work/P3_Intranet/Personal/portal/host-resolver-policy.mjs',
    'work/P3_Intranet/Personal/portal/host-resolver-policy.test.mjs',
    'work/P3_Intranet/Personal/portal/notice-batch.mjs',
    'work/P3_Intranet/Personal/portal/notice-batch.test.mjs',
    'work/P3_Intranet/Personal/portal/notice-list-shape.mjs',
    'work/P3_Intranet/Personal/portal/notice-list-shape.test.mjs',
    'work/P3_Intranet/Personal/portal/page-binding.mjs',
    'work/P3_Intranet/Personal/portal/page-binding.test.mjs',
    'work/P3_Intranet/Personal/portal/portal-categories.mjs',
    'work/P3_Intranet/Personal/portal/proxy-protocol.mjs',
    'work/P3_Intranet/Personal/portal/proxy-protocol.test.mjs',
    'work/P3_Intranet/Personal/portal/recovery-locator.mjs',
    'work/P3_Intranet/Personal/portal/recovery-locator.test.mjs',
    'work/P3_Intranet/Personal/portal/script-notice-entry.mjs',
    'work/P3_Intranet/Personal/portal/script-notice-entry.test.mjs',
    'work/P3_Intranet/Personal/tests/test_acceptance_boundaries.py',
    'work/P3_Intranet/Personal/tests/test_answer_quality.py',
    'work/P3_Intranet/Personal/tests/test_answer_wire.py',
    'work/P3_Intranet/Personal/tests/test_asset_boundary.py',
    'work/P3_Intranet/Personal/tests/test_asset_notice_identity.py',
    'work/P3_Intranet/Personal/tests/test_assets.py',
    'work/P3_Intranet/Personal/tests/test_collector_runtime_lifecycle.py',
    'work/P3_Intranet/Personal/tests/test_complete_list_read.py',
    'work/P3_Intranet/Personal/tests/test_conversation_intent.py',
    'work/P3_Intranet/Personal/tests/test_conversation_memory.py',
    'work/P3_Intranet/Personal/tests/test_conversations.py',
    'work/P3_Intranet/Personal/tests/test_daily_update.py',
    'work/P3_Intranet/Personal/tests/test_grounded_qa.py',
    'work/P3_Intranet/Personal/tests/test_grounded_vectors.py',
    'work/P3_Intranet/Personal/tests/test_hybrid_parent_read.py',
    'work/P3_Intranet/Personal/tests/test_material_categories.py',
    'work/P3_Intranet/Personal/tests/test_notice_batch.py',
    'work/P3_Intranet/Personal/tests/test_p33_postgres_integration.py',
    'work/P3_Intranet/Personal/tests/test_p33_unit.py',
    'work/P3_Intranet/Personal/tests/test_processing.py',
    'work/P3_Intranet/Personal/tests/test_processing_feedback.py',
    'work/P3_Intranet/Personal/tests/test_query_roles.py',
    'work/P3_Intranet/Personal/tests/test_resume_actions.py',
    'work/P3_Intranet/Personal/tests/test_single_notice.py',
    'work/P3_Intranet/Personal/tests/test_single_notice_postgres.py',
    'work/P3_Intranet/Personal/tests/test_sync_journal.py',
    'work/P3_Intranet/Personal/tests/test_time_sync.py',
}
REQUIRED -= {'backend/tests/test_faq_management.py', 'frontend/src/fixtures.js', 'frontend/src/components/DocumentStatus.vue', 'backend/faq_management.py', 'backend/src/documents/faq_management.py', 'backend/faq_evidence.py', 'frontend/src/components/FaqPanel.vue', 'frontend/src/components/FaqWorkspace.vue', 'backend/document_status.py', 'backend/tests/test_faqs.py', 'backend/src/documents/faqs.py', 'backend/faqs.py', 'backend/tests/test_document_status.py', 'backend/src/documents/faq_evidence.py'}
RETIRED_SOURCE_PATHS |= {'backend/tests/test_faq_management.py', 'frontend/src/fixtures.js', 'frontend/src/components/DocumentStatus.vue', 'backend/faq_management.py', 'backend/src/documents/faq_management.py', 'backend/faq_evidence.py', 'frontend/src/components/FaqPanel.vue', 'frontend/src/components/FaqWorkspace.vue', 'backend/document_status.py', 'backend/tests/test_faqs.py', 'backend/src/documents/faqs.py', 'backend/faqs.py', 'backend/tests/test_document_status.py', 'backend/src/documents/faq_evidence.py'}
REQUIRED |= {'scripts/release/package_backend.py','backend/tests/stage3_acceptance.py','backend/tests/stage3_checks.py','backend/tests/test_feature_retirement.py'}

REQUIRED.discard('backend/seed/official_faqs.json')
REQUIRED |= {
    'backend/src/security/cloud_scope.py',
    'scripts/ops/cloud_trial.py',
    'backend/tests/test_cloud_scope.py',
    'backend/tests/test_cloud_archive.py',
    'backend/tests/cloud_mock_check.py',
    'backend/tests/cloud_trial_check.py',
    'backend/tests/cloud_finish_check.py',
}
RETIRED_SOURCE_PATHS.add('backend/seed/official_faqs.json')
# Explicit one-off guides retired by the user's 2026-11-05 document cleanup.
# Required business sources and all other missing tracked paths still fail.
RETIRED_SOURCE_PATHS.update({
    'docs/maintenance/前端与独立服务归位执行说明.md',
    'docs/maintenance/功能裁剪与阶段收口执行说明.md',
    'docs/maintenance/部署切换与遗留门禁准备执行说明.md',
})
PRODUCTION_OPS = {
    'README.md', 'asset_backup.py', 'close_interrupted.py', 'cloud_admin.py',
    'cloud_daily_consent_schema.py', 'local_services.py', 'operation_lock.py',
    'p1_database.py', 'p1_restore.py', 'p2_database.py', 'p3_database.py',
    'p33_setup_retrieval_models.py', 'p33_target_init.py', 'upgrade_assets.py',
    'upgrade_conversations.py', 'upgrade_processing.py', 'web_migrate.py', 'web_service.py',
}


def release_excluded(relative):
    parts = PurePosixPath(relative).parts
    return ('tests' in parts or 'fixtures' in parts or parts[0] in {'work', 'tools'}
            or (parts[0] == 'docs' and relative.endswith('.py'))
            or (len(parts) > 2 and parts[:2] == ('scripts', 'ops')
                and parts[2] not in PRODUCTION_OPS))


REQUIRED = {path for path in REQUIRED if not release_excluded(path)}
REQUIRED |= {
    'backend/src/agent/web_passage.py', 'backend/src/security/web_scope.py',
    'backend/migrations/versions/p3_0005.py', 'backend/migrations/versions/p3_0006.py',
    'scripts/ops/web_service.py', 'scripts/ops/web_migrate.py',
    'scripts/ops/operation_lock.py', 'scripts/setup/install_backend.py',
    'services/portal-collector/src/runtime-budget.mjs',
}

PRIVATE_PROBES = (
    'services/portal-collector/private/edge-profile/Default/Cookies',
    'services/portal-collector/node_modules/playwright/index.mjs',
    'services/document-parser/.venv/pyvenv.cfg',
    'services/document-parser/office-runtime.json',
    'configs/deployment.local.json',
    'var/runtime/personal.json',
    'backend/src/core/.env', 'backend/src/persistence/private/secret.json',
    'backend/tests/_output/source-migration/private-evidence.json',
    'backend/src/parsing/runtime/office-runtime.json',
    'backend/.env', 'backend/data/bjut.sqlite3', 'backend/.venv/pyvenv.cfg',
    'frontend/node_modules/example/index.js', 'frontend/dist/index.html',
    'work/P1_PostgreSQL/runtime/.private/admin.url',
    'work/P1_PostgreSQL/runtime/cluster/PG_VERSION',
    'work/P3_Intranet/Personal/runtime/personal.json',
    'work/P3_Intranet/Personal/private/edge-profile/Default/Cookies',
    'work/P3_Intranet/Personal/private/approved-origins.json',
    'work/P3_Intranet/Personal/runs/example/network.jsonl',
    'work/P3_Intranet/Personal/review_20261022_daily/real-final.json',
    'work/P3_Intranet/Personal/frontend/node_modules/vue/index.js',
    'work/P3_Intranet/Personal/frontend/dist/index.html',
    'work/P3_Intranet/Personal/portal/node_modules/playwright/index.mjs',
    'work/P3_Intranet/Ollama/models/blobs/example', 'work/releases/example/source.zip',
    'output/example.png', '.playwright-cli/example.yml', 'unknown-private-file.txt',
    'work/P3_Intranet/Personal/AssetRuntime/.venv/pyvenv.cfg',
    'work/P3_Intranet/Personal/AssetRuntime/office-runtime.json',
    'work/P3_Intranet/Personal/AssetRuntime/downloads/private-package.tar.gz',
    'work/P3_Intranet/Personal/AssetRuntime/office-root/program/soffice',
)
PRIVATE_PARTS = {'.venv', 'node_modules', 'dist', '__pycache__', '.pytest_cache', 'private',
    '.private', 'runtime', 'runs', 'targets', 'backups', 'uploads', 'models', 'edge-profile', '_output'}
PRIVATE_EXTENSIONS = {'.log', '.jsonl', '.db', '.dump', '.zip', '.7z', '.gz', '.tar', '.pem', '.key'}
TEXT_EXTENSIONS = {'.py', '.ps1', '.md', '.json', '.txt', '.toml', '.js', '.mjs', '.vue', '.css', '.html', '.svg'}
PLACEHOLDERS = {'test', 'password', 'test-password', 'fake-password', 'example', 'placeholder', 'dummy', 'x', 'y'}
SECRET_RULES = (
    ('provider_key', re.compile(r'\bsk-[A-Za-z0-9_-]{24,}')),
    ('private_key', re.compile(r'-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----')),
    ('database_password', re.compile(r'postgres(?:ql)?(?:\+\w+)?://[^/\s:\'"{}]+:([^@\s\'"{}]+)@')),
    ('literal_credential', re.compile(r'''(?im)\b(?:DASHSCOPE_API_KEY|FIRECRAWL_API_KEY|api_key|access_token|client_secret|password)\s*[:=]\s*['"]([A-Za-z0-9_./+=-]{24,})['"]''')),
)


def git(arguments, prefix=()):
    result = subprocess.run(['git', *prefix, *arguments], cwd=ROOT, capture_output=True)
    if result.returncode:
        raise RuntimeError('git_operation_failed: ' + arguments[0])
    return result.stdout


def frontend_source(parts):
    return (len(parts) == 1 and parts[0] in {'.gitignore', 'index.html', 'package.json',
        'package-lock.json', 'vite.config.js', 'README.md'}) or (len(parts) > 1 and parts[0] in {'src', 'public'})


def allowed_source(relative):
    if release_excluded(relative):
        return False
    parts = PurePosixPath(relative).parts
    name = parts[-1]
    if relative in {'.gitignore', 'README.md', 'AGENTS.md', 'CHANGELOG.md', 'VERSION'}:
        return True
    if parts[0] == 'backend':
        return (len(parts) == 2 and (name.endswith('.py') or name in {'.gitignore', '.env.example',
            'pyproject.toml', 'requirements.txt', 'requirements.lock.txt', 'README.md'})) or (
            len(parts) > 2 and parts[1] in {'migrations', 'tests', 'seed'}) or (
            len(parts) > 2 and parts[1] == 'src' and name.endswith('.py'))
    if parts[0] == 'services':
        return (len(parts)>2 and parts[1]=='portal-collector' and (
            (parts[2] in {'src','tests'} and name.endswith('.mjs')) or
            (len(parts)==3 and name in {'package.json','package-lock.json','README.md'}))) or (
            len(parts)>2 and parts[1]=='document-parser' and (
            (parts[2]=='src' and name.endswith('.py')) or
            (len(parts)==3 and name in {'requirements.lock.txt','office-runtime.example.json','README.md'})))
    if parts[0] == 'scripts':
        return len(parts)>=2 and name.endswith(('.py','.ps1','.md'))
    if parts[0] == 'configs':
        return relative=='configs/deployment.example.json'
    if parts[0] == 'frontend':
        return frontend_source(parts[1:])
    if parts[0] == 'tools':
        return len(parts) == 2 and name.endswith(('.py', '.ps1'))
    if parts[0] == 'docs':
        return name.endswith(('.md', '.py'))
    if relative in {'work/P3_Intranet/seed_simulated.py', 'work/P3_Intranet/Ollama/wsl_egress_probe.py'}:
        return True
    if relative.startswith('work/P3_Intranet/Personal/') and len(parts) >= 5:
        folder = parts[3]
        if folder in {'app', 'tests'}:
            return len(parts) == 5 and name.endswith('.py')
        if folder == 'portal':
            return len(parts) == 5 and (name.endswith('.mjs') or name in {'package.json', 'package-lock.json'})
        if folder == 'tools':
            return len(parts) == 5 and name in {'P33.ps1', 'upgrade_conversations.py', 'upgrade_processing.py', 'upgrade_assets.py', 'asset_backup.py', 'SetupAssets.ps1'}
        if folder == 'AssetRuntime':
            return len(parts) == 5 and name in {'requirements.lock.txt', 'office-runtime.example.json'}
        if folder == 'frontend':
            return frontend_source(parts[4:])
    return False


def private_path(relative):
    parts = PurePosixPath(relative.lower()).parts
    name = parts[-1]
    return (any(part in PRIVATE_PARTS for part in parts) or relative.lower().startswith('backend/data/')
        or (name.startswith('.env') and name != '.env.example')
        or Path(name).suffix in PRIVATE_EXTENSIONS or '.sqlite' in name)


def audit(prefix):
    names = sorted(set(git(['ls-files', '--cached', '--others', '--exclude-standard', '-z'], prefix)
        .decode('utf-8').split('\0')) - {''})
    names = [name for name in names if name not in RETIRED_SOURCE_PATHS or (ROOT/name).is_file()]
    findings = [{'path': name, 'kind': 'required_source_missing'} for name in sorted(REQUIRED - set(names))]
    ignored = subprocess.run(['git', *prefix, 'check-ignore', '--no-index', '--stdin', '-z'], cwd=ROOT,
        input=('\0'.join(PRIVATE_PROBES) + '\0').encode(), capture_output=True)
    if ignored.returncode not in (0, 1):
        raise RuntimeError('ignore_probe_failed')
    private_ignored = set(ignored.stdout.decode('utf-8').split('\0')) - {''}
    findings += [{'path': name, 'kind': 'private_ignore_probe_exposed'} for name in sorted(set(PRIVATE_PROBES) - private_ignored)]
    payloads, manifest, placeholders, seen_case = {}, [], [], set()
    for relative in names:
        path = ROOT / relative
        if relative.lower() in seen_case:
            findings.append({'path': relative, 'kind': 'case_collision'})
        seen_case.add(relative.lower())
        if private_path(relative) or not allowed_source(relative):
            findings.append({'path': relative, 'kind': 'not_source_allowlisted'})
            continue  # Never read accidentally included private files.
        if not path.is_file() or path.resolve() != path.absolute():
            findings.append({'path': relative, 'kind': 'missing_or_linked_source'})
            continue
        if path.stat().st_size > 2_000_000:
            findings.append({'path': relative, 'kind': 'large_file_needs_review'})
            continue
        payload = path.read_bytes()
        if path.suffix in TEXT_EXTENSIONS or path.name in {'.gitignore', '.env.example', 'VERSION'}:
            try:
                content = payload.decode('utf-8-sig')
            except UnicodeDecodeError:
                findings.append({'path': relative, 'kind': 'non_utf8_text'})
                continue
            for kind, pattern in SECRET_RULES:
                for match in pattern.finditer(content):
                    value = match.group(1) if match.lastindex else match.group()
                    if value.lower() in PLACEHOLDERS or value.startswith(('sk-test-', 'sk-example-', 'sk-fake-')):
                        placeholders.append({'path': relative, 'kind': kind})
                    else:
                        findings.append({'path': relative, 'line': content.count('\n', 0, match.start()) + 1, 'kind': kind})
        payloads[relative] = payload
        manifest.append({'path': relative, 'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()})
    return payloads, {'files': manifest, 'file_count': len(manifest), 'total_bytes': sum(r['bytes'] for r in manifest),
        'private_probes': len(PRIVATE_PROBES), 'private_probes_ignored': len(private_ignored),
        'findings': findings, 'synthetic_placeholders': placeholders}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not RELEASES.resolve().is_relative_to(ROOT):
        raise RuntimeError('release_directory_outside_workspace')
    audit_dir = RELEASES / '_audit' / uuid4().hex
    audit_dir.mkdir(parents=True, exist_ok=False)
    empty = audit_dir / 'empty-excludes'
    empty.write_text('', encoding='utf-8')
    options = ['-c', 'core.excludesFile=' + str(empty)]
    existing = subprocess.run(['git', 'rev-parse', '--show-toplevel'], cwd=ROOT, capture_output=True)
    if existing.returncode == 0:
        if Path(existing.stdout.decode('utf-8').strip()).resolve() != ROOT:
            raise RuntimeError('refusing_parent_repository')
        prefix = options
    else:
        repo = audit_dir / 'review.git'
        git(['init', '--bare', '--quiet', str(repo)])
        prefix = [*options, '--git-dir=' + str(repo), '--work-tree=' + str(ROOT)]
    payloads, report = audit(prefix)
    report.update({'checked_at': datetime.now().astimezone().isoformat(), 'formal_git_existed': existing.returncode == 0,
        'formal_git_modified': False, 'application_actions': 0, 'network_calls': 0})
    with (audit_dir / 'audit.json').open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    if report['findings']:
        print(json.dumps({'passed': False, 'file_count': report['file_count'], 'findings': report['findings'],
            'audit': str(audit_dir.relative_to(ROOT))}, ensure_ascii=False))
        return 1
    result = {'passed': True, 'file_count': report['file_count'], 'total_bytes': report['total_bytes'],
        'private_probes_ignored': report['private_probes_ignored'], 'audit': str(audit_dir.relative_to(ROOT))}
    if args.output:
        output = args.output.resolve()
        if not output.is_relative_to(RELEASES.resolve()) or output == RELEASES.resolve() or os.path.lexists(output):
            raise RuntimeError('output_must_be_new_directory_inside_work_releases')
        output.mkdir(parents=True, exist_ok=False)
        version = payloads['VERSION'].decode('utf-8').strip()
        if not re.fullmatch(r'\d+\.\d+\.\d+', version):
            raise RuntimeError('invalid_archive_version')
        archive = output / f'BJUT-agent-v{version}-source.zip'
        with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED) as bundle:
            for relative, payload in sorted(payloads.items()):
                info = zipfile.ZipInfo(f'BJUT-agent-v{version}/' + relative, date_time=(2026, 10, 23, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                bundle.writestr(info, payload)
        with zipfile.ZipFile(archive) as bundle:
            for row in report['files']:
                if hashlib.sha256(bundle.read(f'BJUT-agent-v{version}/' + row['path'])).hexdigest() != row['sha256']:
                    raise RuntimeError('archive_verification_failed')
        checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
        report.update({'archive': archive.name, 'archive_sha256': checksum, 'archive_verified': True})
        with (output / 'manifest.json').open('x', encoding='utf-8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
        (output / 'SHA256SUMS.txt').write_text(checksum + '  ' + archive.name + '\n', encoding='ascii')
        result.update({'archive': str(archive.relative_to(ROOT)), 'archive_sha256': checksum})
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
