from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

import pytest
from sqlalchemy import create_engine

HOME = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[3]

TARGET = os.environ.get('P33_REPAIR_TEST_TARGET')
pytestmark = pytest.mark.skipif(not TARGET, reason='Requires an isolated P3.3 repair PostgreSQL target')

from security import portal_security
from persistence import portal_store as store
from ingestion.p33_service import PersonalService
from persistence.postgres_store import configuration
from ingestion.portal_categories import canonical_portal_category


class SyntheticPortal:
    def __init__(self):
        self.calls = []

    def call(self, action, payload=None, *, timeout=900):
        payload = payload or {}
        self.calls.append((action, dict(payload)))
        if action == 'status':
            return {'connected': True}
        if action == 'capture':
            rows = [
                {'id': 'a' * 32, 'title': '材料学院本地实习通知', 'body': '材料科学与工程学院开展实习报名。' * 12,
                 'url': 'https://my.bjut.edu.cn/notice/materials?id=1', 'category': '院部处通告',
                 'department': None, 'list_published_at': '2026-10-20', 'first_published_at': None,
                 'latest_published_at': None, 'first_published_at_raw': None, 'latest_published_at_raw': None,
                 'in_scope': True, 'attachments': []},
                {'id': 'b' * 32, 'title': '计算机学院会议通知', 'body': '计算机学院安排一次校内会议。' * 12,
                 'url': 'https://my.bjut.edu.cn/notice/computer?id=2', 'category': '会议通知',
                 'department': '计算机学院', 'list_published_at': '2026-10-20', 'first_published_at': '2026-10-20',
                 'latest_published_at': '2026-10-20', 'first_published_at_raw': '首次发布时间：2026年10月20日',
                 'latest_published_at_raw': '最新更新时间：2026年10月20日', 'in_scope': True, 'attachments': []},
            ]
            if len(payload.get('categories', [])) == 1 and payload.get('pageLimit') == 1:
                category = payload['categories'][0]
                selected = [row for row in rows if canonical_portal_category(row['category']) == category]
                return {'categories': [{'category': category, 'pages': 1, 'item_count': len(selected),
                                        'complete': True, 'reason': None, 'next_cursor': None}],
                        'listed_count': len(selected), 'notices': selected, 'failures': [],
                        'request_count': 2, 'request_limit': payload['requestLimit'],
                        'complete': True, 'request_limit_hit': False}
            return {'categories': [{'category': name, 'pages': 1, 'item_count': 2, 'complete': True, 'reason': None}
                                   for name in payload['categories']], 'listed_count': 2, 'notices': rows,
                    'failures': [], 'request_count': 7, 'request_limit': payload['requestLimit'],
                    'complete': True, 'request_limit_hit': False}
        raise AssertionError('unexpected collector action')


def test_postgres_personal_sync_filters_after_body_read_and_deduplicates(tmp_path, monkeypatch):
    target = Path(TARGET).resolve()
    descriptor = json.loads(target.read_text('utf-8'))
    assert descriptor.get('data_domain') == 'internal_personal'
    monkeypatch.setattr(portal_security, 'allowed_hosts', lambda _: {'my.bjut.edu.cn'})
    engine = create_engine(configuration(target)['url'], connect_args={'connect_timeout': 5})
    try:
        with engine.begin() as connection:
            database = connection.exec_driver_sql('SELECT current_database()').scalar_one()
            assert database.startswith(('p33_repair_', 'bjut_p1_conv_migration_'))
            # This destructive reset is confined to the explicitly named repair scratch database.
            connection.exec_driver_sql('DROP SCHEMA public CASCADE')
            connection.exec_driver_sql('CREATE SCHEMA public')
            connection.exec_driver_sql('''CREATE TABLE documents (
                id SERIAL PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, source_kind TEXT NOT NULL,
                url TEXT UNIQUE, file_path TEXT, published_at TEXT, collected_at TEXT NOT NULL,
                content_fingerprint TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)))''')
        store.init_schema(target)
        client = SyntheticPortal()
        service = PersonalService(tmp_path / 'personal', target)
        service.client = client
        service.runtime.client = client
        monkeypatch.setattr('retrieval.search.build_index', lambda _target: {'status': 'ready'})

        first = service.sync_for_query('最近两天材料学院的通知有哪些？', trigger='native_model_tool_call')
        assert first['complete'] is True
        assert first['listed_count'] == 2 and first['read_count'] == 2
        assert first['matched_count'] == 1 and first['added'] == 1
        assert first['portal_sync_trigger'] == 'native_model_tool_call'
        capture = next(payload for action, payload in client.calls if action == 'capture')
        assert 'keyword' not in capture and '材料学院' not in json.dumps(capture, ensure_ascii=False)
        assert len(store.notice_rows(target, date_from='2026-10-20', date_to='2026-10-20', limit=10)) == 1

        second = service.sync_for_query('最近两天材料学院的通知有哪些？', trigger='explicit_freshness_policy')
        assert second['complete'] is True and second['unchanged'] == 1 and second['added'] == 0
        assert second['portal_sync_trigger'] == 'explicit_freshness_policy'
        assert second['native_model_tool_call_count'] == 0 and second['policy_forced_call_count'] == 1

        settings = store.get_settings(target)
        settings.update({'enabled': True, 'interval_minutes': 1})
        store.save_settings(target, settings)
        store.set_sync_campaign(target, initial_from='2026-10-14', initial_to='2026-10-20',
                                initial_complete=True)
        with store.connect(target) as connection:
            connection.execute('UPDATE p33_sync_runs SET ended_at=? WHERE id=(SELECT id FROM p33_sync_runs ORDER BY started_at DESC LIMIT 1)',
                               ('2026-10-19T00:00:00+00:00',))

        class OneDueTick:
            calls = 0

            def wait(self, _timeout):
                self.calls += 1
                return self.calls > 1

        service._scheduler_stop = OneDueTick()
        service._schedule_loop()
        deadline = time.monotonic() + 15
        while service.active_run() and time.monotonic() < deadline:
            time.sleep(0.02)
        scheduled = store.latest_run(target)
        assert service._scheduler_stop.calls == 2
        assert not service.active_run()
        assert scheduled['mode'] == 'time_incremental' and scheduled['status'] == 'complete'
        assert scheduled['unchanged'] == 1 and scheduled['added'] == 1

        with store.connect(target) as connection:
            connection.execute('UPDATE p33_sync_runs SET ended_at=? WHERE id=(SELECT id FROM p33_sync_runs ORDER BY started_at DESC LIMIT 1)',
                               ('2026-10-19T00:00:00+00:00',))
        service._scheduler_stop = OneDueTick()
        service._schedule_loop()
        deadline = time.monotonic() + 15
        while service.active_run() and time.monotonic() < deadline:
            time.sleep(0.02)
        scheduled_again = store.latest_run(target)
        assert service._scheduler_stop.calls == 2
        assert not service.active_run()
        assert scheduled_again['mode'] == 'time_incremental' and scheduled_again['status'] == 'complete'
        assert scheduled_again['unchanged'] == 2 and scheduled_again['added'] == 0
        assert store.get_settings(target)['enabled'] is True

        notices = store.notice_rows(target, date_from='2026-10-20', date_to='2026-10-20', limit=10)
        assert len(notices) == 2
        list_only_date = [row for row in notices if row['first_published_at'] is None and row['latest_published_at'] is None]
        assert len(list_only_date) == 1
        assert str(list_only_date[0]['list_published_at']) == '2026-10-20'
        assert list_only_date[0]['first_published_at_raw'] is None and list_only_date[0]['latest_published_at_raw'] is None
        assert store.get_notice(target, list_only_date[0]['document_id'])['revision'] == 1
    finally:
        engine.dispose()
