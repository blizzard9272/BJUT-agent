"""Unread originals are navigation metadata, never model evidence.

An explicit unread-file question bypasses generation. Only verbatim, indexed
parent text may be quoted; no inference about the file's contents is made.
"""
import re
from persistence import asset_store as store
from persistence.postgres_store import engine_for


def card(target, asset_id):
    asset = store.get(target, asset_id)
    if not asset:
        raise ValueError('asset_not_found')
    if (asset.get('asset_role') == 'article_media'
            or asset.get('status') in {'media_ready', 'deleted'}
            or asset.get('review_status') == 'deleted'):
        return None
    parent = store.parent(target, asset['parent_document_id'])
    if asset['parent_fingerprint'] != parent['content_fingerprint']:
        raise ValueError('asset_parent_changed')
    version = None
    if asset.get('current_version'):
        _, version, _ = store.current(target, asset_id)
        if version['status'] in {'ready', 'partial'} and version.get('child_document_id'):
            return None
        store.read_raw(target, asset, version)
    return {'asset_id': asset_id, 'version_id': version['id'] if version else None,
            'original_name': asset['original_name'], 'parent_document_id': parent['id'],
            'parent_title': parent['title'], 'content_scope': 'unread',
            'original_sha256': version['original_sha256'] if version else None,
            'original_size': version['original_size'] if version else None,
            'download_url': f'/api/p33/assets/{asset_id}/original?version_id={version["id"]}' if version else None,
            'detail_url': f'#materials/{parent["id"]}?asset={asset_id}'}


def validate_cards(target, source):
    for item in source.get('unparsed_attachments', []):
        if (not isinstance(item, dict) or item.get('parent_document_id') != source.get('document_id')
                or item != card(target, item.get('asset_id'))):
            raise ValueError('asset_source_changed')


def requested(target, query, focus_ids=()):
    if not store.available(target):
        return []
    with engine_for(str(target)).connect() as connection:
        rows = connection.exec_driver_sql('''SELECT a.id,a.original_name,a.parent_document_id,
            p.title AS parent_title FROM p33_assets a JOIN documents p ON p.id=a.parent_document_id
            WHERE p.enabled=1 AND COALESCE(a.asset_role, 'attachment') != 'article_media'
            AND a.status NOT IN ('media_ready', 'deleted')''').mappings().all()
    named = {row['original_name'] for row in rows
             if re.search(re.escape(row['original_name']) + r'(?![A-Za-z0-9.])', query, re.I)}
    parents = {row['parent_document_id'] for row in rows if row['parent_title'] in query}
    if parents:
        rows = [row for row in rows if row['parent_document_id'] in parents]
    elif focus_ids and not named:
        rows = [row for row in rows if row['parent_document_id'] in focus_ids]
    if named:
        rows = [row for row in rows if row['original_name'] in named]
        if any(sum(row['original_name'] == name for row in rows) > 1 for name in named):
            return [{'ambiguous': True}]
    elif not (parents or focus_ids) or not re.search(r'附件|文件|下载', query):
        return []
    result = []
    for row in rows:
        item = card(target, row['id'])
        if item:
            result.append(item)
    return result


def guarded_result(workflow, state):
    from agent.rag_agent import _result
    from retrieval.search import load_snapshot, make_hit
    focus = state.get('conversation_focus_ids') or [hit['document_id'] for _, hit in state.get('local', {}).values()]
    items = requested(workflow.target, state['query'], focus)
    if not items:
        return None
    common = (workflow.settings.model, state['model_calls'], state['usage_total'], None, [], workflow.budget.snapshot())
    if items[0].get('ambiguous'):
        return _result(state['query'], 'insufficient', '存在同名附件，请补充所属通知名称后再问。', [], [], [], *common)
    _, documents, chunks, _ = load_snapshot(workflow.target)
    sources = []
    for parent_id in dict.fromkeys(item['parent_document_id'] for item in items):
        files = [item for item in items if item['parent_document_id'] == parent_id]
        parent = documents.get(parent_id)
        candidates = [row for row in chunks if row['document_id'] == parent_id]
        if not parent or not candidates:
            from integrations.llm_client import ModelError
            raise ModelError('sources_changed')
        # A filename match supplies actual notice wording. A generic first
        # paragraph is still a valid identity citation, but is not a file summary.
        related = [row for row in candidates if any(item['original_name'] in row['body'] for item in files)]
        if not related:
            related = [row for row in candidates if re.search(r'附件|附表|目录|清单', row['body'])]
        row = (related or candidates)[0]
        source = make_hit(row, parent, 1, workflow.target)
        source.update(citation_id=len(sources)+1, origin='local', unparsed_attachments=files)
        sources.append(source)
    result = _result(state['query'], 'insufficient',
        '这些附件尚未解析。当前只能提供所属通知的说明和原件入口，不能确认附件内部的条款、日期或数据。',
        [], ['附件内部事实尚未读取，请下载原件核对；未读取不代表文件没有相关内容。'],
        sources, *common)
    result['agent']['attachment_boundary'] = 'unread_original_no_generation'
    result['retrieval']['embedding_status'] = 'not_used'
    return result
