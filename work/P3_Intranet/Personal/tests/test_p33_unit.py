from __future__ import annotations

from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import sys

import pytest

HOME = Path(__file__).resolve().parents[1]
ROOT = HOME.parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(HOME / 'app'))

import portal_security
import portal_store
import summary_service
from portal_categories import PORTAL_CATEGORIES, canonical_portal_category
from p33_api import NoticeBatchRequest, SettingsRequest, SingleNoticeRequest


def test_recent_summary_requires_bounded_two_day_scope():
    assert summary_service.is_recent_summary('最近两天校园通知汇总')
    assert summary_service.is_recent_summary('请总结近 两 天公告')
    assert not summary_service.is_recent_summary('最近一周通知汇总')
    assert not summary_service.is_recent_summary('最近两天有哪些新通知')


def test_recent_window_uses_beijing_calendar_dates():
    start, end = summary_service.recent_window(datetime.fromisoformat('2026-10-20T00:15:00+08:00'))
    assert (start, end) == (date(2026, 10, 19), date(2026, 10, 20))


def test_explicit_freshness_policy_does_not_force_other_portal_questions():
    assert portal_security.needs_portal('校内通知最新发布了什么')
    assert portal_security.explicit_portal_freshness('校内通知最新发布了什么')
    assert portal_security.needs_portal('材料学院会议通知正文要求是什么')
    assert not portal_security.explicit_portal_freshness('材料学院会议通知正文要求是什么')


def test_segment_and_batch_limits_keep_all_body_characters():
    body = ('第一条通知内容。\n' * 700).strip()
    source = {'source_key': 'a' * 32, 'title': '测试通知', 'category': '校发通知',
              'latest_published_at': '2026-10-20'}
    segments = summary_service._segments(source, body)
    assert len(segments) > 1
    assert ''.join(item['body'] for item in segments).replace('\n', '') == body.replace('\n', '')
    batches = summary_service._make_batches(segments)
    assert all(len(batch) <= 15 for batch in batches)
    assert sum(len(batch) for batch in batches) == len(segments)


def test_summary_batch_limit_fails_closed_on_oversize_segment():
    with pytest.raises(ValueError, match='summary_segment_too_large'):
        summary_service._make_batches([{'body': 'x' * 8000, 'title': 'x'}])


def test_portal_url_requires_exact_persisted_campus_host(tmp_path):
    def destination(host, address):
        payload = {'host': host, 'protocol': 'https', 'port': 443, 'addresses': [address]}
        return payload | {'destination_id': sha256(json.dumps(payload, separators=(',', ':')).encode()).hexdigest()}
    policy = {'version': 2, 'legacy_origins': ['my.bjut.edu.cn'], 'destinations': [
        destination('my.bjut.edu.cn', '172.21.96.235'), destination('oa.bjut.edu.cn', '10.20.30.40')]}
    (tmp_path / 'approved-origins.json').write_text(json.dumps(policy), encoding='utf-8')
    assert portal_security.validate_portal_url('https://my.bjut.edu.cn/page/site/index', tmp_path)
    assert portal_security.validate_portal_url('https://oa.bjut.edu.cn/notice/1', tmp_path)
    with pytest.raises(ValueError):
        portal_security.validate_portal_url('https://unapproved.bjut.edu.cn/notice/1', tmp_path)
    with pytest.raises(ValueError):
        portal_security.validate_portal_url('https://user:secret@oa.bjut.edu.cn/notice/1', tmp_path)
    with pytest.raises(ValueError):
        portal_security.validate_portal_url('http://oa.bjut.edu.cn/notice/1', tmp_path)


def test_portal_scope_does_not_forward_question_terms():
    scope = portal_security.query_scope('最近两天计算机学院通知里有没有招聘？')
    assert set(scope) == {'date_from', 'date_to', 'date_field', 'keyword', 'keywords', 'categories'}
    assert scope['keyword'] == '计算机学院'
    assert scope['keywords'] == ['计算机学院']
    assert '招聘' not in json.dumps(scope, ensure_ascii=False)
    assert '最近两天' not in json.dumps(scope, ensure_ascii=False)
    assert scope['categories'] == list(PORTAL_CATEGORIES)


def test_portal_categories_normalize_legacy_labels_without_losing_eight_column_catalog():
    assert len(PORTAL_CATEGORIES) == 8
    assert canonical_portal_category('院部处通告') == '院部处通知'
    assert canonical_portal_category('院部处通知／通告') == '院部处通知'
    assert canonical_portal_category('院部处通知/通告') == '院部处通知'
    assert canonical_portal_category('院部处通知通告') == '院部处通知'
    assert SingleNoticeRequest(category='院部处通告').category == '院部处通知'
    assert NoticeBatchRequest(category='院部处通知／通告').category == '院部处通知'
    settings = SettingsRequest(enabled=False, interval_minutes=60,
        categories=['校发通知', '院部处通告'], page_limit=20, item_limit=200,
        request_limit=400, delay_ms=1000)
    assert settings.categories == ['校发通知', '院部处通知']


def test_notice_fingerprint_ignores_dynamic_counts_and_date_format_only():
    first = portal_store.content_fingerprint(
        '同一通知', '正文第一段。\n阅读次数：1', 'https://my.bjut.edu.cn/notice/1',
        '学校办公室', '院部处通告', '2026-10-20', '2026-10-20',
        list_published_at='2026-10-20', first_published_at_raw='首次发布时间：2026年10月20日')
    repeated = portal_store.content_fingerprint(
        '同一通知', '正文第一段。\n阅读次数：9,871', 'https://my.bjut.edu.cn/notice/1',
        '学校办公室', '院部处通知', '2026-10-20', '2026-10-21',
        list_published_at='2026-10-21', first_published_at_raw='首次发布时间：2026/10/20')
    changed = portal_store.content_fingerprint(
        '同一通知', '正文第一段。\n正文新增条件。\n阅读次数：9,871', 'https://my.bjut.edu.cn/notice/1',
        '学校办公室', '院部处通知', '2026-10-20', '2026-10-21')
    assert first == repeated
    assert first != changed
    split_count = portal_store.content_fingerprint(
        '同一通知', '正文第一段。\n阅读次数：\n9,871\n', 'https://my.bjut.edu.cn/notice/1',
        '学校办公室', '院部处通知', '2026-10-20', '2026-10-20')
    assert split_count == first


def test_college_filter_runs_against_full_local_body_and_explicit_freshness_is_separate():
    assert portal_security.matches_local_scope({'title': '关于招聘的通知', 'department': None,
        'body': '材料科学与工程学院现开展本地实习招聘。'}, ['材料学院'])
    assert not portal_security.matches_local_scope({'title': '计算机学院会议', 'department': None,
        'body': '会议安排见附件。'}, ['材料学院'])
    assert portal_security.explicit_portal_freshness('请查一下最新发布的通知')
    assert not portal_security.explicit_portal_freshness('请问学院会议通知的正文要求是什么')


def test_legacy_host_only_allowlist_does_not_authorize_local_source_open(tmp_path):
    (tmp_path / 'approved-origins.json').write_text(
        json.dumps({'version': 1, 'origins': ['my.bjut.edu.cn', 'lgn.bjut.edu.cn']}), encoding='utf-8')
    with pytest.raises(ValueError, match='portal_url_unverified_host'):
        portal_security.validate_portal_url('https://my.bjut.edu.cn/page/site/index', tmp_path)


def test_portal_url_storage_removes_sensitive_query_values(monkeypatch, tmp_path):
    monkeypatch.setattr(portal_security, 'allowed_hosts', lambda _: {'my.bjut.edu.cn'})
    value = portal_store.normalized_url(
        'https://my.bjut.edu.cn/page/view?id=notice&sessionId=private&token=secret&utm_source=test')
    assert value == 'https://my.bjut.edu.cn/page/view?id=notice'
    assert 'secret' not in value and 'private' not in value

