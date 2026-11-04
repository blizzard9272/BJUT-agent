from __future__ import annotations

from pathlib import Path
import sys

import pytest

HOME = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[3]

from security import portal_security
from agent import section_read


def test_explicit_local_scope_phrases_prevent_portal_routing():
    for query in (
        '仅使用已入库资料，不联网补查：校内会议通知有哪些参会人员？',
        '只根据已入库资料，不联网补查：校内会议通知有哪些参会人员？',
        '只使用已保存资料，列出全部参会人员。',
    ):
        assert portal_security.local_sources_only(query)
        assert not portal_security.needs_portal(query)


def test_complete_enumeration_intent_is_not_tied_to_one_notice_title():
    assert section_read.needs_complete_read('这次会议参会人员都有谁？')
    assert section_read.needs_complete_read('请完整列出各部门及所有限定条件')
    assert not section_read.needs_complete_read('会议地点在哪里？')


def test_numbered_list_keeps_all_items_and_multiline_qualifiers_without_next_section():
    body = (
        '参会人员包括：\n'
        '1、校领导。\n'
        '2、二级单位负责人。\n'
        '3、相关职能部门人员。\n'
        '4、学院分管负责人。\n'
        '5、教师代表。\n'
        '6、工作人员。\n'
        '7、各学院人事负责人，及人事处、党委组织部、教师工作部相关人员。\n'
        '\n'
        '   其中，涉及本单位工作的人员一并参加。\n'
        '8、受聘人员代表。\n'
        '9、其他有关人员。\n'
        '\n其他事项\n'
        '1、会场安排另行通知。\n'
        '2、请提前入场。'
    )
    groups = section_read.numbered_list_groups(body)
    assert [len(group['items']) for group in groups] == [9, 2]
    assert '其中，涉及本单位工作的人员一并参加。' in groups[0]['items'][6]['text']
    assert '其他事项' not in groups[0]['items'][-1]['text']
    selected = section_read.select_related_excerpt(body + ('归档说明。' * 3000), '参会人员都有谁', '岗位聘任动员大会')
    assert selected['complete']
    assert len(selected['required_items']) == 9
    assert '其他事项' not in selected['excerpt']


def test_short_document_read_is_bounded_and_fails_closed_when_too_long():
    assert section_read.select_related_excerpt('短文正文。', '列出全部事项')['strategy'] == 'whole_document'
    oversized = '所有参会人员应按岗位聘任规定出席。\n\n' + ('无关内容。\n' * 5000)
    selected = section_read.select_related_excerpt(oversized, '列出所有人员')
    assert not selected['complete']
    assert selected['strategy'] == 'related_section'


def test_existing_portal_snapshot_accepts_exact_legacy_fingerprint_without_rewriting_source(monkeypatch):
    from datetime import date
    from integrations import local_model
    from persistence import portal_store
    from retrieval import search as retrieval
    from agent import section_read
    from persistence import storage

    body = '现有本地通知正文。' * 20
    notice = {'document_id': 41, 'title': '现有通知', 'body': body,
              'normalized_url': 'https://my.bjut.edu.cn/notice/existing',
              'category': '院部处通告', 'department': None,
              'first_published_at': date(2026, 10, 20), 'latest_published_at': date(2026, 10, 21),
              'list_published_at': date(2026, 10, 21),
              'first_published_at_raw': '首次发布时间：2026年10月20日',
              'latest_published_at_raw': '最新更新时间：2026年10月21日',
              'revision': 1}
    notice['content_fingerprint'] = portal_store.legacy_content_fingerprint(
        notice['title'], body, notice['normalized_url'], notice['department'], notice['category'],
        notice['first_published_at'].isoformat(), notice['latest_published_at'].isoformat(),
        list_published_at=notice['list_published_at'].isoformat(),
        first_published_at_raw=notice['first_published_at_raw'],
        latest_published_at_raw=notice['latest_published_at_raw'])
    document = {'id': 41, 'title': notice['title'], 'body': body, 'enabled': True,
                'content_fingerprint': 'document-fingerprint', 'status_revision': 0}
    read = {'document_id': 41, 'content_fingerprint': 'document-fingerprint', 'status_revision': 0,
            'body_sha256': section_read.body_sha256(body), 'excerpt': body,
            'excerpt_sha256': section_read.body_sha256(body), '_base_hit': {'document_id': 41},
            'portal_fingerprint': section_read._portal_fingerprint(notice), 'portal_revision': 1}
    monkeypatch.setattr(retrieval, 'validate_evidence', lambda *_args: None)
    monkeypatch.setattr(storage, 'get_document', lambda *_args: dict(document))
    monkeypatch.setattr(local_model, 'evidence_allowed', lambda *_args: True)
    monkeypatch.setattr(portal_store, 'get_notice', lambda *_args: dict(notice))
    section_read.validate_read(read, object())
