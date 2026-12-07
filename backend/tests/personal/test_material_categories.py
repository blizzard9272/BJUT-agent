from pathlib import Path
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient

HOME = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[3]

from api import p33_api
from ingestion.portal_categories import PORTAL_CATEGORIES, canonical_portal_category


def _row(document_id, title, *, source_kind='web', enabled=True, category=None, portal=True):
    is_file = source_kind == 'file'
    return {
        'id': document_id,
        'title': title,
        'source_kind': source_kind,
        'url': None if is_file else f'https://my.bjut.edu.cn/synthetic/{document_id}',
        'published_at': None,
        'collected_at': '2026-10-22T00:00:00+00:00',
        'content_fingerprint': 'a' * 64,
        'enabled': enabled,
        'file_name': f'synthetic-{document_id}.txt' if is_file else None,
        'file_size': 32 if is_file else None,
        'download_url': f'/api/documents/{document_id}/original' if is_file else None,
        'space_id': 'synthetic-personal-space',
        'data_domain': 'internal_personal',
        'portal_category_raw': category,
        '_portal_relation_exists': portal,
    }


def _client(monkeypatch, rows):
    monkeypatch.setattr(p33_api, 'load_material_rows', lambda _target: rows)
    app = FastAPI()
    app.include_router(p33_api.make_router(service=None, target=Path('synthetic.pg.json')))
    return TestClient(app)


def test_canonical_taxonomy_and_legacy_label_compatibility():
    assert PORTAL_CATEGORIES == (
        '校发通知', '会议通知', '院部处通知', '教学通告', '公示公告', '学术海报', '学校工作信息', '院部处工作信息'
    )
    assert canonical_portal_category('院部处通告') == '院部处通知'
    assert canonical_portal_category('院部处通知／通告') == '院部处通知'
    assert canonical_portal_category('院部处通知 / 通告') == '院部处通知'
    assert canonical_portal_category('院部处通知通告') == '院部处通知'
    assert canonical_portal_category('未登记栏目') is None


def test_material_list_orders_all_dates_before_frontend_pagination(monkeypatch, tmp_path):
    import sqlite3
    from persistence import asset_store
    from security import data_domains

    database = tmp_path / 'materials.sqlite3'
    def connect(_target):
        connection = sqlite3.connect(database)
        connection.row_factory = sqlite3.Row
        return connection

    connection = connect(database)
    connection.executescript('''
        CREATE TABLE documents(id INTEGER PRIMARY KEY,title TEXT,source_kind TEXT,url TEXT,
            published_at TEXT,collected_at TEXT,content_fingerprint TEXT,enabled INTEGER,
            file_name TEXT,file_size INTEGER);
        CREATE TABLE p33_notices(document_id INTEGER,category TEXT,source_key TEXT);
    ''')
    for ident, published, collected in [
        (99, '2026-10-21', '2026-12-07T12:00:00+00:00'),
        (1, '2026-12-03', '2026-12-03T09:00:00+00:00'),
        (2, '2026-12-03', '2026-12-03T12:00:00+00:00'),
        (3, '2026-12-03', '2026-12-03T11:00:00+00:00'),
        (4, '2026-12-03', '2026-12-03T12:00:00+00:00'),
        (101, None, '2026-12-07T12:00:00+00:00'),
        (102, None, '2026-12-06T12:00:00+00:00'),
    ]:
        connection.execute('INSERT INTO documents VALUES(?,?,?,?,?,?,?,?,?,?)',
                           (ident, '合成排序资料', 'web', 'https://www.bjut.edu.cn/example',
                            published, collected, 'a' * 64, 1, None, None))
    connection.commit()
    connection.close()
    monkeypatch.setattr(p33_api.store, 'connect', connect)
    monkeypatch.setattr(asset_store, 'available', lambda _: False)
    monkeypatch.setattr(data_domains, 'policy', lambda _: {'space_id': 'synthetic'})
    app = FastAPI()
    app.include_router(p33_api.make_router(service=None, target=database))
    with TestClient(app) as client:
        response = client.get('/api/p33/materials')
        assert response.status_code == 200
        assert [row['id'] for row in response.json()['items']] == [4, 2, 3, 1, 99, 101, 102]


def test_material_api_filters_all_rows_and_returns_stable_empty_category_options(monkeypatch):
    rows = [
        _row(i + 1, f'合成栏目 {category}', category=category,
             enabled=category != '学术海报')
        for i, category in enumerate(PORTAL_CATEGORIES)
    ]
    rows.extend([
        _row(9, '合成旧标签', category='院部处通告'),
        _row(10, '合成旧标签斜线', category='院部处通知 / 通告'),
        _row(11, '合成未映射门户栏目', category='待核对栏目'),
        _row(12, '合成公开网页资料', portal=False),
        # A file cannot become a portal record even if a bad join/fixture supplies a relation.
        _row(13, '合成上传文件', source_kind='file', category='校发通知', portal=True),
        # This match is deliberately last in the complete metadata set.
        _row(100, '联合筛选合成通知', category='校发通知'),
    ])
    client = _client(monkeypatch, rows)

    response = client.get('/api/p33/materials')
    assert response.status_code == 200
    all_data = response.json()
    assert all_data['total'] == len(rows) == len(all_data['items'])
    assert len(all_data['portal_categories']) == 10
    option_counts = {row['value']: row['count'] for row in all_data['portal_categories']}
    assert option_counts['all'] == len(rows)
    assert option_counts['non_portal'] == 2
    assert option_counts['院部处通知'] == 3
    assert option_counts['学术海报'] == 1
    assert set(PORTAL_CATEGORIES).issubset(option_counts)

    legacy_rows = client.get('/api/p33/materials?portal_category=院部处通知').json()
    assert legacy_rows['total'] == 3
    assert {row['portal_category_raw'] for row in legacy_rows['items']} == {
        '院部处通知', '院部处通告', '院部处通知 / 通告'
    }
    assert {row['portal_category'] for row in legacy_rows['items']} == {'院部处通知'}

    non_portal = client.get('/api/p33/materials?portal_category=non_portal').json()
    assert non_portal['total'] == 2
    file_row = next(row for row in non_portal['items'] if row['source_kind'] == 'file')
    assert file_row['is_portal_document'] is False
    assert file_row['portal_category'] is None and file_row['portal_category_raw'] is None

    combined = client.get('/api/p33/materials', params={
        'q': '联合', 'source_kind': 'web', 'enabled': 'true', 'portal_category': '校发通知'
    }).json()
    assert combined['total'] == len(combined['items']) == 1
    assert combined['items'][0]['id'] == 100

    empty = client.get('/api/p33/materials', params={
        'source_kind': 'web', 'enabled': 'true', 'portal_category': '学术海报'
    }).json()
    assert empty['total'] == 0 and empty['items'] == []
    assert next(row for row in empty['portal_categories'] if row['value'] == '学术海报')['count'] == 0

    assert client.get('/api/p33/materials?portal_category=unknown').status_code == 422
    client.close()
