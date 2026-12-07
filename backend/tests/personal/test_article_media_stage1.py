"""Stage 1 tests: schema v3, worker thumbnail/filtering, anchors, classification, and bounded auto-fetch."""
from __future__ import annotations

from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
import base64
import json
import subprocess
import sys

import pytest

from documents import asset_policy, asset_service, media_binding
from integrations.portal_client import PortalError
from persistence import asset_store as store

ROOT = Path(__file__).resolve().parents[3]
PARSER_PYTHON = ROOT / 'var' / 'tools' / 'document-parser' / '.venv' / 'Scripts' / 'python.exe'
WORKER_PATH = ROOT / 'services' / 'document-parser' / 'src' / 'worker.py'


def _make_test_images(tmp_path: Path) -> dict[str, Path]:
    script = """
from pathlib import Path
import sys
from PIL import Image

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)

# 1. Normal landscape JPEG (800x600)
Image.new('RGB', (800, 600), (20, 120, 180)).save(out / 'normal.jpg', format='JPEG')

# 2. EXIF orientation=6 (stored 600x400 -> transposed 400x600)
img = Image.new('RGB', (600, 400), (180, 60, 40))
exif = img.getexif()
exif[274] = 6
img.save(out / 'exif6.jpg', format='JPEG', exif=exif)

# 3. Small icon (80x80 -> filtered small_image)
Image.new('RGB', (80, 80), (10, 10, 10)).save(out / 'small.png', format='PNG')

# 4. Horizontal decorative strip (1200x120 -> filtered decorative_strip)
Image.new('RGB', (1200, 120), (200, 200, 200)).save(out / 'strip.png', format='PNG')

# 5. Tall poster (750x3500 -> kept!)
Image.new('RGB', (750, 3500), (240, 240, 220)).save(out / 'poster.png', format='PNG')
"""
    subprocess.run([str(PARSER_PYTHON), '-c', script, str(tmp_path / 'fixtures')], check=True)
    return {p.stem: p for p in (tmp_path / 'fixtures').iterdir()}


def test_worker_media_thumbnail_filtering_and_exif(tmp_path):
    if not PARSER_PYTHON.is_file():
        pytest.skip('document-parser venv unavailable')
    images = _make_test_images(tmp_path)

    def run_worker(img_path: Path, out_name: str):
        out_dir = tmp_path / out_name
        out_dir.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            [str(PARSER_PYTHON), str(WORKER_PATH)],
            input=json.dumps({'operation': 'media_thumbnail', 'path': str(img_path), 'output': str(out_dir)}).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        return json.loads(res.stdout), out_dir

    small, _ = run_worker(images['small'], 'out_small')
    assert small['filtered'] is True and small['reason'] == 'small_image'

    strip, _ = run_worker(images['strip'], 'out_strip')
    assert strip['filtered'] is True and strip['reason'] == 'decorative_strip'

    exif6, out_exif = run_worker(images['exif6'], 'out_exif')
    assert exif6['filtered'] is False
    assert (exif6['width'], exif6['height']) == (400, 600)
    assert exif6['thumb_mime'] in {'image/webp', 'image/png'}
    thumb_bytes = (out_exif / exif6['thumb_name']).read_bytes()
    assert sha256(thumb_bytes).hexdigest() == exif6['thumb_sha256']

    poster, _ = run_worker(images['poster'], 'out_poster')
    assert poster['filtered'] is False
    assert (poster['width'], poster['height']) == (750, 3500)


def test_asset_store_upgrade_sql_and_deleted_slot_protection(monkeypatch):
    assert store.SCHEMA_VERSION == 3
    statements: list[str] = []

    class FakeConn:
        def exec_driver_sql(self, sql, params=None):
            statements.append(sql.strip())
            if 'SELECT version FROM p33_asset_schema' in sql:
                return SimpleNamespace(scalar=lambda: 1)
            return SimpleNamespace(scalar=lambda: None)

    monkeypatch.setattr(store, 'policy', lambda *_: {'data_domain': 'internal_personal', 'external_allowed': False})
    monkeypatch.setattr(store, 'engine_for', lambda *_: SimpleNamespace(begin=lambda: nullcontext(FakeConn())))
    store.upgrade('synthetic.pg.json')
    joined = '\n'.join(statements)
    assert 'ADD COLUMN IF NOT EXISTS parent_status_revision' in joined
    assert 'ADD COLUMN IF NOT EXISTS asset_role' in joined
    assert 'ADD COLUMN IF NOT EXISTS ocr_status' in joined
    assert 'CREATE TABLE IF NOT EXISTS p33_media_blacklist' in joined
    assert 'UPDATE p33_asset_schema SET version=%s' in joined

    # register() must NOT resurrect status='deleted' even when parent_fingerprint changes
    executed: list[str] = []
    deleted_row = {
        'id': 'a' * 32,
        'parent_document_id': 9,
        'slot_key': 'url:123',
        'status': 'deleted',
        'review_status': 'deleted',
        'parent_fingerprint': 'old_fp',
        'anchor_json': '{}',
    }

    class FakeRegisterConn:
        def exec_driver_sql(self, sql, params=None):
            executed.append(sql)
            if 'FOR UPDATE' in sql:
                return SimpleNamespace(mappings=lambda: SimpleNamespace(first=lambda: deleted_row))
            raise AssertionError(f'Unexpected write on deleted asset: {sql}')

    monkeypatch.setattr(store, 'parent', lambda *_: {'id': 9, 'content_fingerprint': 'new_fp', 'status_revision': 0})
    monkeypatch.setattr(store, 'engine_for', lambda *_: SimpleNamespace(begin=lambda: nullcontext(FakeRegisterConn())))
    result = store.register('synthetic.pg.json', 9, 'pic.jpg', 'image', slot='url:123', asset_role='article_media')
    assert result['status'] == 'deleted'
    assert len(executed) == 1


def test_media_binding_anchors_and_boundary_survival():
    body = (
        '第一段介绍学院开展学术交流活动的具体安排与时间节点。\n\n'
        '第二段详细说明现场参观路线与实验室开放情况，包含多个参观点位。\n\n'
        '第三段提醒参会师生提前报名并遵守校园管理规定。'
    )
    anchor = media_binding.resolve_dom_anchor(
        body,
        {
            'prev_text': '现场参观路线与实验室开放情况，包含多个参观点位。',
            'next_text': '第三段提醒参会师生提前报名并遵守校园管理规定。',
            'alt': '实验室现场',
            'caption': '图1 实验室现场',
        },
    )
    assert anchor['prev_paragraph_index'] == 2
    assert anchor['next_paragraph_index'] == 3
    assert anchor['bound_anchors'][0]['paragraph_start'] == 2

    segments = media_binding.document_segments(body)
    assert len(segments) == 3
    media_row = {'id': 'm1', 'status': 'media_ready', 'review_status': 'pending', 'anchor_json': json.dumps(anchor)}

    # Matches preceding paragraph (segment 1) AND boundary-adjacent next paragraph (segment 2)
    assert [m['id'] for m in media_binding.match_media_to_span(
        [media_row], body, char_start=segments[1]['char_start'], char_end=segments[1]['char_end'], locator=segments[1]['locator']
    )] == ['m1']
    assert [m['id'] for m in media_binding.match_media_to_span(
        [media_row], body, char_start=segments[2]['char_start'], char_end=segments[2]['char_end'], locator=segments[2]['locator']
    )] == ['m1']
    assert media_binding.match_media_to_span(
        [media_row], body, char_start=segments[0]['char_start'], char_end=segments[0]['char_end'], locator=segments[0]['locator']
    ) == []

    # Manual re-binding to segment 0 stores original char/paragraph anchors
    manual_anchors = media_binding.segments_to_anchors(segments, [0])
    manual_row = {
        'id': 'm1',
        'status': 'media_ready',
        'review_status': 'approved',
        'anchor_json': json.dumps({**anchor, 'bound_anchors': manual_anchors, 'manual_override': True}),
    }
    assert [m['id'] for m in media_binding.match_media_to_span(
        [manual_row], body, char_start=segments[0]['char_start'], char_end=segments[0]['char_end'], locator=segments[0]['locator']
    )] == ['m1']
    assert media_binding.match_media_to_span(
        [manual_row], body, char_start=segments[1]['char_start'], char_end=segments[1]['char_end'], locator=segments[1]['locator']
    ) == []


def test_zero_cost_suspected_text_image_classification():
    long_body = '学院召开教学工作推进会，重点研讨人才培养方案改革、实践课程建设与教学督导反馈机制。' * 8
    assert media_binding.classify_suspected_text_image(long_body, width=1200, height=800, media_count=4) is False
    assert media_binding.classify_suspected_text_image('详见下图。', width=800, height=600, media_count=1) is True
    assert media_binding.classify_suspected_text_image(long_body, width=750, height=3500, media_count=1) is True


def test_register_notice_auto_fetch_filters_blacklist_and_budget(tmp_path, monkeypatch):
    if not PARSER_PYTHON.is_file():
        pytest.skip('document-parser venv unavailable')
    images = _make_test_images(tmp_path)
    normal_bytes = images['normal'].read_bytes()
    small_bytes = images['small'].read_bytes()
    strip_bytes = images['strip'].read_bytes()
    blacklisted_bytes = b'BLACKLISTED_DUPLICATE_IMAGE_BYTES'
    blacklisted_sha = sha256(blacklisted_bytes).hexdigest()

    parent_doc = {
        'id': 11,
        'title': '工作信息通知',
        'body': '第一段工作情况介绍。\n\n第二段现场活动详情，内容充实完整，记录各学院推进情况。' * 4,
        'source_kind': 'web',
        'enabled': True,
        'content_fingerprint': 'f' * 64,
        'status_revision': 0,
    }
    state_assets: dict[str, dict] = {}
    saved_media: list[dict] = []

    monkeypatch.setattr(store, 'available', lambda *_: True)
    monkeypatch.setattr(store, 'parent', lambda *_: parent_doc)
    monkeypatch.setattr(store, 'blacklist_hashes', lambda *_: [blacklisted_sha])
    monkeypatch.setattr(store, 'is_blacklisted', lambda _, h: h == blacklisted_sha)
    monkeypatch.setattr(store, 'get_by_slot', lambda *_: None)

    def fake_register(target, document_id, name, kind, **kwargs):
        aid = sha256((kwargs.get('slot') or name).encode()).hexdigest()[:32]
        row = {
            'id': aid,
            'parent_document_id': document_id,
            'slot_key': kwargs.get('slot'),
            'original_name': name,
            'source_url': kwargs.get('source_url'),
            'kind': kind,
            'status': 'discovered',
            'asset_role': kwargs.get('asset_role', 'attachment'),
            'review_status': kwargs.get('review_status', 'pending'),
            'anchor_json': json.dumps(kwargs.get('anchor') or {}),
            'display_order': kwargs.get('display_order', 0),
        }
        state_assets[aid] = row
        return row

    def fake_save_media(target, asset_id, name, raw, thumb_raw, **kwargs):
        state_assets[asset_id]['status'] = 'media_ready'
        state_assets[asset_id]['original_name'] = name
        saved_media.append({'asset_id': asset_id, 'name': name, 'thumb_mime': kwargs['thumb_mime']})
        return {'id': 'v' * 32, 'status': 'media_ready'}, False

    monkeypatch.setattr(store, 'register', fake_register)
    monkeypatch.setattr(store, 'save_media_version', fake_save_media)

    status_updates: list[tuple[str, str]] = []

    class FakeExecConn:
        def exec_driver_sql(self, sql, params=None):
            if 'UPDATE p33_assets SET status=' in sql:
                status_updates.append((params[2], params[0]))
                state_assets[params[2]]['status'] = params[0]

    monkeypatch.setattr(asset_service, 'engine_for', lambda *_: SimpleNamespace(begin=lambda: nullcontext(FakeExecConn())))

    responses = {
        'https://portal.bjut.edu.cn/download?id=1': {'bytes': base64.b64encode(normal_bytes).decode(), 'content_type': 'image/jpeg'},
        'https://portal.bjut.edu.cn/icon.png': {'bytes': base64.b64encode(small_bytes).decode(), 'content_type': 'image/png'},
        'https://portal.bjut.edu.cn/line.png': {'bytes': base64.b64encode(strip_bytes).decode(), 'content_type': 'image/png'},
        'https://portal.bjut.edu.cn/qr.png': {'skipped': True, 'reason': 'media_blacklisted'},
        'https://other.bjut.edu.cn/pic?id=9': PortalError('unverified_destination_blocked'),
    }

    class FakeClient:
        def call(self, action, payload, timeout=35):
            assert action == 'download-asset'
            assert payload['requireImage'] is True
            assert payload['maximum'] == asset_policy.MAX_MEDIA_IMAGE_BYTES
            res = responses[payload['url']]
            if isinstance(res, Exception):
                raise res
            return res

    svc = asset_service.AssetService(tmp_path / 'target.pg.json', tmp_path, client=FakeClient(), runtime_python=PARSER_PYTHON)
    try:
        # 1. Extensionless URL + junk filters + blacklist + unapproved domain
        notice = {
            'content_assets': [
                {'kind': 'image', 'url': 'https://portal.bjut.edu.cn/download?id=1', 'name': '正文图片-1', 'display_order': 0, 'anchor': {'prev_text': '第一段工作情况介绍。'}},
                {'kind': 'image', 'url': 'https://portal.bjut.edu.cn/icon.png', 'name': '正文图片-2', 'display_order': 1},
                {'kind': 'image', 'url': 'https://portal.bjut.edu.cn/line.png', 'name': '正文图片-3', 'display_order': 2},
                {'kind': 'image', 'url': 'https://portal.bjut.edu.cn/qr.png', 'name': '正文图片-4', 'display_order': 3},
                {'kind': 'image', 'url': 'https://other.bjut.edu.cn/pic?id=9', 'name': '正文图片-5', 'display_order': 4},
                {'kind': 'inline_image', 'bytes': base64.b64encode(normal_bytes).decode(), 'name': '正文图片-6.jpg', 'display_order': 5},
            ]
        }
        svc.register_notice(notice, 11, auto_fetch_media=True, media_budget={'remaining_bytes': 10 * 1024 * 1024})
        assert len(saved_media) == 2
        assert saved_media[0]['name'] == '正文图片-1.jpg'
        assert saved_media[1]['name'] == '正文图片-6.jpg'
        # Small, strip, and blacklisted images never entered state_assets
        assert len(state_assets) == 3
        unapproved = [row for row in state_assets.values() if row.get('source_url') == 'https://other.bjut.edu.cn/pic?id=9']
        assert len(unapproved) == 1 and unapproved[0]['status'] == 'permission_required'

        # 2. Exceeding per-notice 12-image limit registers remaining images as discovered (never unsupported)
        state_assets.clear()
        saved_media.clear()
        many_notice = {
            'content_assets': [
                {'kind': 'image', 'url': f'https://portal.bjut.edu.cn/download?id={i}', 'name': f'正文图片-{i}', 'display_order': i}
                for i in range(14)
            ]
        }
        responses.update({
            f'https://portal.bjut.edu.cn/download?id={i}': {'bytes': base64.b64encode(normal_bytes).decode(), 'content_type': 'image/jpeg'}
            for i in range(14)
        })
        svc.register_notice(many_notice, 11, auto_fetch_media=True, media_budget={'remaining_bytes': 80 * 1024 * 1024})
        assert len(saved_media) == asset_policy.MAX_MEDIA_PER_NOTICE == 12
        discovered_only = [row for row in state_assets.values() if row['status'] == 'discovered']
        assert len(discovered_only) == 2
    finally:
        svc.close()
