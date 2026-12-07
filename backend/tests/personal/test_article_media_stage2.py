"""Stage 2 tests: asset_boundary guardrails, sidecar BM25/Dense retrieval, present_sources, and ASGI APIs."""
from __future__ import annotations

import base64
from contextlib import nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
from fastapi.routing import APIRoute
import numpy as np
import pytest

from agent import answer_pack, evidence_reader, grounded_qa, local_retrieval_graph, personal_graph
from api import asset_api, p33_api
from documents import asset_boundary, asset_service, media_binding
from persistence import asset_store as store
from persistence.storage import connect, init_db
from retrieval import evidence_retrieval, media_caption_index, search as retrieval


def _setup_sqlite_notice(tmp_path: Path):
    db_path = tmp_path / 'stage2.sqlite3'
    init_db(db_path)
    body = (
        '第一段通知校园开放日主会场位于科学楼礼堂，欢迎师生积极参加。\n\n'
        '第二段公布各学院参观点位与现场志愿服务安排，请按时段前往。'
    )
    title = '北京工业大学2026年校园开放日通知'
    url = 'https://my.bjut.edu.cn/synthetic/open-day-2026'
    from ingestion.ingestion import DocumentInput
    doc_in = DocumentInput(title=title, body=body, url=url, published_at='2026-10-01')
    fp = doc_in.fingerprint()
    with connect(db_path) as c, c:
        c.execute(
            "INSERT INTO documents(id,title,body,source_kind,url,published_at,collected_at,content_fingerprint,enabled) "
            "VALUES(1,?,?,'web',?,'2026-10-01',?,?,1)",
            (title, body, url, datetime.now(timezone.utc).isoformat(), fp),
        )
    retrieval.build_index(db_path)
    return db_path, title, body, fp


def test_asset_boundary_never_blocks_article_media(monkeypatch):
    rows = [
        {'id': 'a' * 32, 'original_name': '正文图片-1.jpg', 'parent_document_id': 7, 'parent_title': '图文通知',
         'parent_fingerprint': 'f' * 64, 'asset_role': 'article_media', 'status': 'media_ready', 'review_status': 'pending'},
        {'id': 'b' * 32, 'original_name': '正文图片-2.jpg', 'parent_document_id': 7, 'parent_title': '图文通知',
         'parent_fingerprint': 'f' * 64, 'asset_role': 'article_media', 'status': 'discovered', 'review_status': 'pending'},
        {'id': 'c' * 32, 'original_name': '附件清单.pdf', 'parent_document_id': 7, 'parent_title': '图文通知',
         'parent_fingerprint': 'f' * 64, 'asset_role': 'attachment', 'status': 'discovered', 'review_status': 'not_applicable'},
    ]

    class FakeConn:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def exec_driver_sql(self, sql, params=None):
            assert "COALESCE(a.asset_role, 'attachment') != 'article_media'" in sql
            filtered = [r for r in rows if r['asset_role'] != 'article_media' and r['status'] not in {'media_ready', 'deleted'}]
            return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: filtered))

    monkeypatch.setattr(store, 'available', lambda *_: True)
    monkeypatch.setattr(asset_boundary, 'engine_for', lambda *_: SimpleNamespace(connect=FakeConn))
    monkeypatch.setattr(store, 'get', lambda _, aid: next((r for r in rows if r['id'] == aid), None))
    monkeypatch.setattr(store, 'parent', lambda *_: {'id': 7, 'title': '图文通知', 'content_fingerprint': 'f' * 64})

    # card() returns None for article_media regardless of status
    assert asset_boundary.card(None, 'a' * 32) is None
    assert asset_boundary.card(None, 'b' * 32) is None
    assert asset_boundary.requested(None, '图文通知的正文图片-1.jpg里写了什么', focus_ids=[7]) == []
    # Real unread PDF attachment is still returned by card() / requested()
    pdf_cards = asset_boundary.requested(None, '图文通知的附件清单.pdf里写了什么', focus_ids=[7])
    assert len(pdf_cards) == 1 and pdf_cards[0]['asset_id'] == 'c' * 32


def test_sidecar_retrieval_preserves_chunks_and_finds_manual_caption(tmp_path, monkeypatch):
    db_path, title, body, fp = _setup_sqlite_notice(tmp_path)
    runtime_dir = tmp_path / 'runtime'
    runtime_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('BJUT_RUNTIME_ROOT', str(runtime_dir))
    state_before, docs_before, rows_before, _ = retrieval.load_snapshot(db_path)
    checksum_before = state_before['checksum']
    chunk_snapshot_before = [dict(r) for r in rows_before]
    anchor = media_binding.resolve_dom_anchor(body, {'prev_text': '请按时段前往。'})
    caption_row = {
        'id': 'm' * 32,
        'parent_document_id': 1,
        'original_name': '现场海报.jpg',
        'display_order': 0,
        'anchor_json': json.dumps(anchor),
        'manual_description': '星辰实验室签约仪式将于10月18日上午9点在科学楼二层大厅举行。',
        'current_version': 'v' * 32,
        'status': 'media_ready',
        'review_status': 'approved',
        'parent_title': title,
        'parent_body': body,
        'parent_fingerprint': fp,
    }

    monkeypatch.setattr(store, 'available', lambda *_: True)
    monkeypatch.setattr(store, 'active_media_captions', lambda *_: [caption_row])

    # 1. Core chunks & checksum remain 100% unchanged; historical hit stays valid
    historical_hit = retrieval.make_hit(rows_before[1], docs_before[1], 1.0, db_path)
    retrieval.validate_evidence({'hits': [historical_hit]}, db_path)
    state_after, _, rows_after, _ = retrieval.load_snapshot(db_path)
    assert state_after['checksum'] == checksum_before
    assert rows_after == chunk_snapshot_before

    # 2. search.search() finds bound chunk when query terms appear ONLY in manual_description
    res = retrieval.search('星辰实验室签约仪式什么时候举行', db_path, limit=5)
    assert res['status'] == 'ok'
    assert res['hits'][0]['chunk_id'] == rows_before[1]['id']
    assert res['hits'][0]['excerpt'] == rows_before[1]['body']

    # 3. evidence_retrieval.recall() finds bound chunk via BM25 AND sidecar local Dense
    model_digest = '1' * 64
    dims = evidence_retrieval.DIMENSIONS
    q_vec = np.zeros(dims, dtype=np.float32); q_vec[0] = 1.0
    doc_vec_0 = np.zeros(dims, dtype=np.float32); doc_vec_0[1] = 1.0
    doc_vec_1 = np.zeros(dims, dtype=np.float32); doc_vec_1[2] = 1.0
    cap_vec = np.zeros(dims, dtype=np.float32); cap_vec[0] = 1.0

    # Write synthetic main chunk index + sidecar caption index
    main_path = evidence_retrieval.index_path()
    main_path.parent.mkdir(parents=True, exist_ok=True)
    full_ids = [r['id'] for r in rows_before]
    ids_arr = np.asarray(full_ids, dtype=np.int64)
    vecs_arr = np.stack([doc_vec_0, doc_vec_1]).astype(np.float32)
    manifest = evidence_retrieval._manifest(state_before, model_digest)
    manifest['matrix_digest'] = evidence_retrieval._matrix_digest(ids_arr, vecs_arr)
    np.savez(main_path, manifest=json.dumps(manifest), ids=ids_arr, vectors=vecs_arr)
    evidence_retrieval._load_index.cache_clear()

    cap_key = media_caption_index._caption_key(caption_row, model_digest)
    media_caption_index._save_local_sidecar(
        media_caption_index.sidecar_npz_path(db_path),
        [caption_row['id']],
        [cap_key],
        np.stack([cap_vec]).astype(np.float32),
        model_digest,
    )
    monkeypatch.setattr(evidence_retrieval, '_verify_model', lambda *_: None)
    monkeypatch.setattr(evidence_retrieval, '_embed', lambda *_, **__: np.stack([q_vec]))

    ranked, meta = evidence_retrieval.recall(
        '星辰实验室签约仪式', docs_before, rows_before, state_before, full_ids,
        {'model_digest': model_digest, 'dense_provider': 'local', 'bm25_top_k': 10, 'dense_top_k': 10, 'rrf_top_k': 16, 'rrf_constant': 60},
        target=db_path,
    )
    assert meta['mode'] == 'hybrid_chunk_rrf'
    assert ranked and ranked[0][0] == rows_before[1]['id']

    # 4. grounded_qa + evidence_reader + local_retrieval_graph + answer_pack keep media_notes
    selected, _ = grounded_qa.rank_documents(
        '星辰实验室签约仪式在哪举行', docs_before, rows_before,
        media_notes_by_doc={1: [media_caption_index.format_media_note(caption_row)]},
        media_notes_by_chunk={rows_before[1]['id']: [media_caption_index.format_media_note(caption_row)]},
    )
    assert selected and selected[0][4]['id'] == rows_before[1]['id']

    from persistence import portal_store
    monkeypatch.setattr(portal_store, 'get_notice', lambda *_: None)
    monkeypatch.setattr(store, 'validate_child', lambda *_: None)
    monkeypatch.setattr(local_retrieval_graph, '_source_version', lambda *_: ('local_document', 'document:1', f'content:{fp};status:0'))
    local, reads, _ = evidence_reader.read_selected(
        '星辰实验室签约仪式何时举行', db_path, [(0, 0, 1.0, docs_before[1], rows_before[1])], rows_before,
        ['星辰实验室签约仪式时间'],
        media_notes_by_chunk={rows_before[1]['id']: [media_caption_index.format_media_note(caption_row)]},
    )
    task = {'task_id': 'a' * 24, 'round_no': 1, 'branch': 'local', 'query': '星辰实验室签约仪式何时举行', 'items': ['星辰实验室签约仪式时间']}
    ev = local_retrieval_graph._evidence({'expanded_reads': reads}, local_retrieval_graph.cloud_intent.RetrievalTask.model_validate(task), db_path)
    assert len(ev) == 1
    assert ev[0].covered_items == ['星辰实验室签约仪式时间']
    assert ev[0].media_notes and '关联配图说明' in ev[0].media_notes[0]

    pack = answer_pack.build_answer_pack(
        '星辰实验室签约仪式何时举行', title, ['星辰实验室签约仪式时间'],
        [dict(ev[0].model_dump(), key='L1')],
    )
    assert pack['covered_items'] == ['星辰实验室签约仪式时间']


def test_present_sources_attaches_related_media(monkeypatch):
    body = '第一段文字。\n\n第二段文字。'
    anchor1 = media_binding.resolve_dom_anchor(body, {'prev_text': '第一段文字。'})
    anchor2 = {
        **media_binding.resolve_dom_anchor(body, {'prev_text': '第一段文字。'}),
        'prev_paragraph_index': 1,
        'manual_override': True,
        'bound_anchors': [{'paragraph_start': 2, 'paragraph_end': 2, 'char_start': body.index('第二段'), 'char_end': len(body)}],
    }
    rows = [
        {
            'id': '1' * 32, 'parent_document_id': 10, 'original_name': '图1.webp',
            'current_version': 'a' * 32, 'thumb_path': 'media/thumb.webp', 'thumb_sha256': 's' * 64,
            'parent_fingerprint': 'p' * 64, 'version_parent_fingerprint': 'p' * 64, 'parent_status_revision': 0,
            'display_order': 0, 'anchor_json': json.dumps(anchor1), 'manual_description': '第一段说明',
            'image_width': 800, 'image_height': 600, 'review_status': 'approved', 'status': 'media_ready',
        },
        {
            'id': '2' * 32, 'parent_document_id': 10, 'original_name': '图2.webp',
            'current_version': 'b' * 32, 'thumb_path': 'media/thumb.webp', 'thumb_sha256': 's' * 64,
            'parent_fingerprint': 'p' * 64, 'version_parent_fingerprint': 'p' * 64, 'parent_status_revision': 0,
            'display_order': 1, 'anchor_json': json.dumps(anchor2), 'manual_description': '第二段说明',
            'image_width': 800, 'image_height': 600, 'review_status': 'pending', 'status': 'media_ready',
        },
    ]
    monkeypatch.setattr(store, 'available', lambda *_: True)
    monkeypatch.setattr(store, 'source_info', lambda *_: None)
    monkeypatch.setattr(store, 'parent', lambda *_: {'id': 10, 'title': '测试通知', 'body': body, 'content_fingerprint': 'p' * 64, 'status_revision': 0})
    monkeypatch.setattr(store, 'list_article_media', lambda *_, **__: rows)
    from persistence import portal_store
    monkeypatch.setattr(portal_store, 'get_notice', lambda *_: None)
    monkeypatch.setattr(store, 'validate_child', lambda *_: None)

    result = {
        'sources': [{'document_id': 10, 'locator': '正文第1段', 'excerpt': '第一段文字。'}],
        'retrieval': {'hits': [{'document_id': 10, 'locator': '正文第2段', 'excerpt': '第二段文字。'}]},
    }
    personal_graph.present_sources(result, Path('synthetic.pg.json'))
    assert result['sources'][0]['article_media_total'] == 2
    assert [m['asset_id'] for m in result['sources'][0]['related_media']] == ['1' * 32]
    assert result['sources'][0]['related_media'][0]['locator_label'] == '正文第1段关联配图'
    hit_media = result['retrieval']['hits'][0]['related_media']
    assert [m['asset_id'] for m in hit_media] == ['1' * 32, '2' * 32]
    assert {m['asset_id']: m['locator_label'] for m in hit_media} == {
        '1' * 32: '正文第1段关联配图',
        '2' * 32: '正文第2段关联配图',
    }


def test_stage2_route_media_apis_and_ocr_state_machine(tmp_path, monkeypatch):
    # Test media_store state() & publish() preservation for article_media + FastAPI routes without sockets
    body = '第一段通知内容，说明会议背景与时间。\n\n第二段通知内容，介绍分会场议程与报告人。'
    fp = 'f' * 64
    parent_doc = {
        'id': 5, 'title': '图文会议通知', 'body': body, 'source_kind': 'web',
        'url': 'https://my.bjut.edu.cn/n/5', 'enabled': True, 'content_fingerprint': fp, 'status_revision': 0,
    }
    anchor2 = media_binding.resolve_dom_anchor(body, {'prev_text': '介绍分会场议程与报告人。'})
    media_id = 'a' * 32
    ver_id = 'v' * 32
    url_media_id = 'b' * 32
    thumb_bytes = b'RIFFxxxxWEBPVP8 '
    thumb_sha = sha256(thumb_bytes).hexdigest()
    raw_bytes = b'\xff\xd8\xff\xe0RAWJPEG'
    raw_sha = sha256(raw_bytes).hexdigest()

    assets_db = {
        media_id: {
            'id': media_id, 'parent_document_id': 5, 'slot_key': 'url:1', 'original_name': '海报.jpg',
            'source_url': 'https://my.bjut.edu.cn/img/1', 'kind': 'image', 'parent_fingerprint': fp,
            'current_version': ver_id, 'status': 'media_ready', 'error_code': None, 'destination_json': '{}',
            'asset_role': 'article_media', 'display_order': 0, 'anchor_json': json.dumps(anchor2),
            'manual_description': '', 'review_status': 'pending', 'suspected_text_image': True,
            'ocr_status': 'none', 'original_sha256': raw_sha, 'original_size': len(raw_bytes),
            'child_document_id': None, 'manifest_json': None, 'manifest_sha256': None, 'index_json': '{}',
            'parse_status': 'media_ready', 'version_parent_fingerprint': fp, 'parent_status_revision': 0,
            'thumb_path': 'media/thumb.webp', 'thumb_sha256': thumb_sha, 'thumb_mime': 'image/webp',
            'image_width': 800, 'image_height': 1600,
        },
        url_media_id: {
            'id': url_media_id, 'parent_document_id': 5, 'slot_key': 'url:2', 'original_name': '正文图片-2',
            'source_url': 'https://my.bjut.edu.cn/download?id=2', 'kind': 'image', 'parent_fingerprint': fp,
            'current_version': None, 'status': 'discovered', 'error_code': None, 'destination_json': '{}',
            'asset_role': 'article_media', 'display_order': 1, 'anchor_json': json.dumps(anchor2),
            'manual_description': '', 'review_status': 'pending', 'suspected_text_image': False,
            'ocr_status': 'none', 'original_sha256': None, 'original_size': None,
            'child_document_id': None, 'manifest_json': None, 'manifest_sha256': None, 'index_json': '{}',
            'parse_status': None, 'version_parent_fingerprint': None, 'parent_status_revision': None,
            'thumb_path': None, 'thumb_sha256': None, 'thumb_mime': None,
            'image_width': None, 'image_height': None,
        },
        'd' * 32: {
            'id': 'd' * 32, 'parent_document_id': 5, 'slot_key': 'url:3', 'original_name': '学院配图-3.jpg',
            'source_url': 'https://caup.bjut.edu.cn/uploads/3.jpg', 'kind': 'image', 'parent_fingerprint': fp,
            'current_version': None, 'status': 'permission_required', 'error_code': 'unverified_destination_blocked',
            'destination_json': '{}', 'asset_role': 'article_media', 'display_order': 2, 'anchor_json': json.dumps(anchor2),
            'manual_description': '', 'review_status': 'pending', 'suspected_text_image': False,
            'ocr_status': 'none', 'original_sha256': None, 'original_size': None,
            'child_document_id': None, 'manifest_json': None, 'manifest_sha256': None, 'index_json': '{}',
            'parse_status': None, 'version_parent_fingerprint': None, 'parent_status_revision': None,
            'thumb_path': None, 'thumb_sha256': None, 'thumb_mime': None,
            'image_width': None, 'image_height': None,
        },
    }
    blacklist_db: dict[str, dict] = {}
    ocr_jobs: list[str] = []
    embed_calls: list[int] = []

    monkeypatch.setattr(store, 'available', lambda *_: True)
    monkeypatch.setattr(store, 'parent', lambda _, did: parent_doc if did == 5 else (_ for _ in ()).throw(ValueError('asset_parent_unavailable')))
    monkeypatch.setattr(store, 'get', lambda _, aid: assets_db.get(aid))
    monkeypatch.setattr(store, 'current', lambda _, aid: (
        assets_db[aid],
        {
            'id': assets_db[aid]['current_version'], 'asset_id': aid,
            'original_name': assets_db[aid]['original_name'],
            'original_sha256': assets_db[aid]['original_sha256'],
            'original_size': assets_db[aid]['original_size'],
            'raw_path': 'original.jpg', 'parent_fingerprint': fp, 'parent_status_revision': 0,
            'thumb_path': assets_db[aid]['thumb_path'], 'thumb_sha256': assets_db[aid]['thumb_sha256'],
            'thumb_mime': assets_db[aid]['thumb_mime'], 'status': assets_db[aid]['status'],
        },
        parent_doc,
    ) if aid in assets_db and assets_db[aid].get('current_version') else (_ for _ in ()).throw(ValueError('asset_not_found')))
    monkeypatch.setattr(store, 'read_thumb', lambda _, a, v: (thumb_bytes, 'image/webp'))
    monkeypatch.setattr(store, 'list_article_media', lambda _, did, include_deleted=False: [
        r for r in assets_db.values() if r['parent_document_id'] == did and (include_deleted or r['status'] != 'deleted')
    ])

    def fake_update_meta(target, aid, *, expected_parent=None, anchor=None, manual_description=None, review_status=None):
        row = assets_db[aid]
        old_desc = row['manual_description']
        old_anchor = row['anchor_json']
        if anchor is not None:
            row['anchor_json'] = store.encode(anchor)
        if manual_description is not None:
            row['manual_description'] = manual_description.strip()
        if review_status is not None:
            row['review_status'] = review_status
        changed = (row['manual_description'] != old_desc) or (bool(row['manual_description']) and row['anchor_json'] != old_anchor)
        return row, changed

    monkeypatch.setattr(store, 'update_media_metadata', fake_update_meta)
    monkeypatch.setattr(store, 'mark_document_media_reviewed', lambda _, did, expected_parent=None: sum(
        1 for r in assets_db.values() if r['parent_document_id'] == did and r['status'] != 'deleted' and not r.update(review_status='approved')
    ))

    def fake_soft_delete(target, aid, *, expected_parent=None, blacklist_duplicate=False, reason='duplicate_junk'):
        row = assets_db[aid]
        if blacklist_duplicate and row.get('original_sha256'):
            blacklist_db[row['original_sha256']] = {'sha256': row['original_sha256'], 'reason': reason, 'original_name': row['original_name']}
        had_caption = bool((row.get('manual_description') or '').strip())
        row['status'] = 'deleted'
        row['review_status'] = 'deleted'
        return {'deleted': True, 'asset_id': aid, 'blacklisted': bool(blacklist_duplicate and row.get('original_sha256')),
                'sha256': row.get('original_sha256'), 'had_caption': had_caption, 'had_child_document': False}

    monkeypatch.setattr(store, 'soft_delete_media', fake_soft_delete)
    monkeypatch.setattr(store, 'blacklist_hashes', lambda *_: list(blacklist_db))
    monkeypatch.setattr(store, 'is_blacklisted', lambda _, h: h in blacklist_db)
    monkeypatch.setattr(store, 'list_blacklist', lambda *_: list(blacklist_db.values()))
    monkeypatch.setattr(store, 'remove_blacklist', lambda _, h: bool(blacklist_db.pop(h, None)))
    monkeypatch.setattr(store, 'begin_media_ocr', lambda _, aid, expected_parent=None: (
        {'id': assets_db[aid]['current_version']},
        (ocr_jobs.append(aid) or ('j' * 32)),
        False,
    ))
    monkeypatch.setattr(store, 'save_media_version', lambda _, aid, name, raw, thumb, **kw: (
        assets_db[aid].update(
            original_name=name, current_version='w' * 32, status='media_ready',
            original_sha256=sha256(raw).hexdigest(), thumb_path='media/thumb.webp',
            thumb_sha256=sha256(thumb).hexdigest(), thumb_mime=kw['thumb_mime'],
            image_width=kw['width'], image_height=kw['height'], version_parent_fingerprint=fp,
        ) or ({'id': 'w' * 32}, False)
    ))
    monkeypatch.setattr(media_caption_index, 'prepare_media_embeddings', lambda *_: (embed_calls.append(1) or {'status': 'ready'}))

    caup_dest_id = '9' * 64
    approved_caup = {'value': False}

    class FakeClient:
        def call(self, action, payload, timeout=35):
            if action == 'asset-check':
                dest = {'host': 'caup.bjut.edu.cn', 'protocol': 'https', 'port': 443,
                        'addresses': ['172.21.96.18'], 'destination_id': caup_dest_id}
                return {'approved': approved_caup['value'], 'reason': None if approved_caup['value'] else 'destination_unverified', 'destination': dest}
            if action == 'approve-destination':
                assert payload['destination_id'] == caup_dest_id
                approved_caup['value'] = True
                return {'approved': True}
            assert action == 'download-asset'
            return {'bytes': base64.b64encode(raw_bytes).decode(), 'content_type': 'image/png'}

    def fake_exec(sql, params=None):
        if sql.strip().startswith('UPDATE p33_assets SET destination_json='):
            dest_json, st, err, aid = params
            assets_db[aid]['destination_json'] = dest_json
            if assets_db[aid]['current_version'] is None:
                assets_db[aid]['status'] = st
                assets_db[aid]['error_code'] = err
        return SimpleNamespace(mappings=lambda: SimpleNamespace(first=lambda: None))

    svc = asset_service.AssetService(tmp_path / 'target.pg.json', tmp_path, client=FakeClient(), index_builder=lambda *_: {})
    monkeypatch.setattr(svc, '_process_media_thumbnail', lambda *_: ({
        'filtered': False, 'format': 'PNG', 'width': 640, 'height': 480,
        'thumb_name': 'thumb.webp', 'thumb_mime': 'image/webp', 'thumb_sha256': thumb_sha,
    }, thumb_bytes))
    monkeypatch.setattr(svc.pool, 'submit', lambda *args: None)
    monkeypatch.setattr(asset_service, 'engine_for', lambda *_: SimpleNamespace(
        connect=lambda: nullcontext(SimpleNamespace(exec_driver_sql=fake_exec)),
        begin=lambda: nullcontext(SimpleNamespace(exec_driver_sql=fake_exec)),
    ))

    # Mock material listing rows for p33_api media_review filter
    monkeypatch.setattr(p33_api, 'load_material_rows', lambda *_: [
        {
            'id': 5, 'title': '图文会议通知', 'source_kind': 'web', 'url': 'https://my.bjut.edu.cn/n/5',
            'published_at': '2026-10-01', 'collected_at': '2026-10-01T00:00:00+00:00',
            'content_fingerprint': fp, 'enabled': True, 'file_name': None, 'file_size': None,
            'download_url': None, 'space_id': 's', 'data_domain': 'internal_personal',
            'portal_category_raw': '院部处工作信息', '_portal_relation_exists': True,
            'media_total': 2, 'media_pending_count': 2, 'media_suspected_text_count': 1,
        },
        {
            'id': 6, 'title': '纯文字通知', 'source_kind': 'web', 'url': 'https://my.bjut.edu.cn/n/6',
            'published_at': '2026-10-02', 'collected_at': '2026-10-02T00:00:00+00:00',
            'content_fingerprint': 'c' * 64, 'enabled': True, 'file_name': None, 'file_size': None,
            'download_url': None, 'space_id': 's', 'data_domain': 'internal_personal',
            'portal_category_raw': '校发通知', '_portal_relation_exists': True,
            'media_total': 0, 'media_pending_count': 0, 'media_suspected_text_count': 0,
        },
    ])

    asset_router = asset_api.make_router(svc)
    p33_router = p33_api.make_router(service=None, target=tmp_path / 'target.pg.json')

    def route_for(router, method: str, path: str) -> APIRoute:
        for route in router.routes:
            if isinstance(route, APIRoute) and route.path == path and method in (route.methods or set()):
                return route
        raise AssertionError(f'Missing route {method} {path}')

    try:
        # 1. Safe media preview headers & version mismatch 409
        r_media_route = route_for(asset_router, 'GET', '/api/p33/assets/{asset_id}/media')
        res_ok = r_media_route.endpoint(media_id, version_id=ver_id)
        assert res_ok.status_code == 200
        assert res_ok.media_type == 'image/webp'
        assert res_ok.headers['x-content-type-options'] == 'nosniff'
        assert res_ok.headers['cache-control'] == 'no-store'
        assert res_ok.headers['etag'] == f'"{thumb_sha}"'
        assert res_ok.body == thumb_bytes

        with pytest.raises(HTTPException) as exc_ver:
            r_media_route.endpoint(media_id, version_id='0' * 32)
        assert exc_ver.value.status_code == 409

        # 2. Document media workspace payload
        r_doc_route = route_for(asset_router, 'GET', '/api/p33/documents/{document_id}/media')
        doc_data = r_doc_route.endpoint(5)
        assert len(doc_data['chunks']) == 2
        assert doc_data['summary']['total'] == 3
        assert doc_data['summary']['suspected_text_count'] == 1
        assert doc_data['summary']['undownloaded_count'] == 2

        # 3. Missing/stale X-Parent-Fingerprint returns 409; valid PATCH updates binding & caption
        r_patch_route = route_for(asset_router, 'PATCH', '/api/p33/assets/{asset_id}/media')
        with pytest.raises(HTTPException) as exc_missing_fp:
            r_patch_route.endpoint(
                media_id,
                asset_api.MediaUpdate(manual_description='test'),
                x_parent_fingerprint=None,
            )
        assert exc_missing_fp.value.status_code == 409
        with pytest.raises(HTTPException) as exc_stale_fp:
            r_patch_route.endpoint(
                media_id,
                asset_api.MediaUpdate(manual_description='test'),
                x_parent_fingerprint='0' * 64,
            )
        assert exc_stale_fp.value.status_code == 409

        pdata = r_patch_route.endpoint(
            media_id,
            asset_api.MediaUpdate(
                bound_segment_indices=[0],
                manual_description='会议日程表详情',
                review_status='approved',
            ),
            x_parent_fingerprint=fp,
        )
        assert pdata['index_updated'] is True
        assert pdata['media']['bound_segment_indices'] == [0]
        assert json.loads(assets_db[media_id]['anchor_json'])['manual_override'] is True
        assert len(embed_calls) == 1

        # 4. Manual fetch on discovered URL-only image -> media_ready
        r_fetch_route = route_for(asset_router, 'POST', '/api/p33/assets/{asset_id}/media/fetch')
        fetch_data = r_fetch_route.endpoint(url_media_id, x_parent_fingerprint=fp)
        assert fetch_data['status'] == 'media_ready'
        assert fetch_data['media']['original_name'] == '正文图片-2.png'

        # 4b. Verify + approve + fetch on permission_required campus-subdomain media -> media_ready
        r_verify_route = route_for(asset_router, 'POST', '/api/p33/assets/{asset_id}/verify')
        r_approve_route = route_for(asset_router, 'POST', '/api/p33/assets/{asset_id}/approve')
        verify_res = r_verify_route.endpoint('d' * 32)
        assert verify_res['approved'] is False
        assert verify_res['destination']['destination_id'] == caup_dest_id
        approve_res = r_approve_route.endpoint('d' * 32, asset_api.Approval(destination_id=caup_dest_id))
        assert approve_res['approved'] is True
        assert assets_db['d' * 32]['status'] == 'discovered'
        caup_fetch = r_fetch_route.endpoint('d' * 32, x_parent_fingerprint=fp)
        assert caup_fetch['status'] == 'media_ready'
        assert caup_fetch['media']['original_name'] == '学院配图-3.png'

        # 5. Trigger OCR (202) preserves thumb_path and anchor_json
        r_ocr_route = route_for(asset_router, 'POST', '/api/p33/assets/{asset_id}/ocr')
        assert r_ocr_route.status_code == 202
        ocr_data = r_ocr_route.endpoint(media_id, x_parent_fingerprint=fp)
        assert ocr_data['status'] == 'queued'
        assert ocr_jobs == [media_id]
        assert assets_db[media_id]['thumb_path'] == 'media/thumb.webp'
        assert json.loads(assets_db[media_id]['anchor_json'])['manual_override'] is True

        # 6. Mark document reviewed
        r_rev_route = route_for(asset_router, 'POST', '/api/p33/documents/{document_id}/media/mark-reviewed')
        rev_data = r_rev_route.endpoint(5, x_parent_fingerprint=fp)
        assert rev_data['updated_count'] >= 1

        # 7. Delete + blacklist + view/remove blacklist
        r_del_route = route_for(asset_router, 'DELETE', '/api/p33/assets/{asset_id}/media')
        del_data = r_del_route.endpoint(
            media_id,
            blacklist_duplicate=True,
            reason='duplicate_junk',
            x_parent_fingerprint=fp,
        )
        assert del_data['blacklisted'] is True
        assert len(embed_calls) == 2

        with pytest.raises(HTTPException) as exc_deleted:
            r_media_route.endpoint(media_id, version_id=ver_id)
        assert exc_deleted.value.status_code == 404

        r_bl_route = route_for(asset_router, 'GET', '/api/p33/media-blacklist')
        bl_data = r_bl_route.endpoint()
        assert len(bl_data['items']) == 1
        r_bl_del_route = route_for(asset_router, 'DELETE', '/api/p33/media-blacklist/{sha256}')
        bl_del_data = r_bl_del_route.endpoint(raw_sha)
        assert bl_del_data['removed'] is True

        # 8. Materials media_review filter
        r_mat_route = route_for(p33_router, 'GET', '/api/p33/materials')
        mat = r_mat_route.endpoint(
            q='',
            source_kind=None,
            enabled=None,
            portal_category='all',
            published_from=None,
            published_to=None,
            media_review='suspected_text',
        )
        assert mat['media_review_counts'] == {'all': 2, 'pending': 1, 'suspected_text': 1, 'has_media': 1}
        assert [item['id'] for item in mat['items']] == [5]
    finally:
        svc.close()


def test_store_state_keeps_article_media_displayable_on_ocr_needs_review(monkeypatch):
    # Verify SQL logic of store.state() keeps article_media displayable when OCR returns needs_review/failed
    statements: list[tuple[str, tuple]] = []

    class FakeConn:
        def exec_driver_sql(self, sql, params=None):
            statements.append((' '.join(sql.split()), params))
            if 'SELECT a.asset_role' in sql:
                return SimpleNamespace(mappings=lambda: SimpleNamespace(first=lambda: {
                    'asset_role': 'article_media', 'thumb_path': 'media/thumb.webp', 'child_document_id': None,
                }))
            return SimpleNamespace()

    monkeypatch.setattr(store, 'engine_for', lambda *_: SimpleNamespace(begin=lambda: nullcontext(FakeConn())))
    store.state('synthetic.pg.json', 'a' * 32, 'v' * 32, 'j' * 32, 'needs_review')
    asset_update = [p for sql, p in statements if 'UPDATE p33_assets SET status=' in sql]
    assert asset_update == [('media_ready', 'needs_review', None, 'a' * 32, 'v' * 32)]
