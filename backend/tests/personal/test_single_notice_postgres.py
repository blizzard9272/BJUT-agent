"""Synthetic notices against an explicit fresh scratch PG, never a live target."""
import os
from pathlib import Path
import sys
from uuid import uuid4

import pytest

HOME = Path(__file__).resolve().parents[1]
from persistence.postgres_store import engine_for, configuration
from persistence import portal_store as store

TARGET = os.environ.get('P33_SINGLE_STORAGE_TEST_TARGET')


@pytest.mark.skipif(not TARGET, reason='Explicit isolated storage test target required')
def test_real_pg_added_unchanged_updated_and_archived_body():
    target = Path(TARGET).resolve()
    with engine_for(str(target)).connect() as connection:
        database = connection.exec_driver_sql('SELECT current_database()').scalar_one()
        assert database == configuration(target)['database']
        assert database.startswith(('bjut_p1_p33single_', 'bjut_p1_conv_migration_'))
        enabled_type = connection.exec_driver_sql("SELECT data_type FROM information_schema.columns WHERE table_schema='public' AND table_name='documents' AND column_name='enabled'").scalar_one()
        assert enabled_type == 'integer'
    ident = uuid4().hex
    notice = {'title': 'Synthetic PostgreSQL notice', 'body': 'Synthetic first body. ' * 12,
              'url': 'https://my.bjut.edu.cn/notice/synthetic-' + ident, 'category': '校发通知',
              'first_published_at': '2026-10-20', 'latest_published_at': '2026-10-20'}
    store.start_run(target, ident, 'manual', ['校发通知'])
    try:
        assert store.upsert_notice(target, notice, ident) == 'added'
        assert store.upsert_notice(target, notice, ident) == 'unchanged'
        original = store.notice_for_url(target, notice['url'])
        first_body = notice['body'].strip()
        notice['body'] += 'New synthetic requirement.'
        assert store.upsert_notice(target, notice, ident) == 'updated'
        assert store.upsert_notice(target, notice, ident) == 'unchanged'
        current = store.get_notice(target, original['document_id'])
        assert current['body'] == notice['body'].strip() and current['revision'] == 2
        assert store.notice_for_url(target, notice['url'])['document_id'] == original['document_id']
        with engine_for(str(target)).connect() as connection:
            old = connection.exec_driver_sql('SELECT body,revision FROM p33_notice_versions WHERE source_key=%s', (original['source_key'],)).one()
        assert old == (first_body, 1)
    finally:
        store.finish_run(target, ident, 'incomplete', {'complete': False, 'error_code': 'synthetic_storage_test'})
