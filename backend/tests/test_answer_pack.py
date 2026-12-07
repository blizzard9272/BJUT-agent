"""The answer pack must prove each asked item before generation."""

import json

from agent import answer_pack


def _record(title, body, key='E1'):
    return {'key': key, 'source_kind': 'public_web', 'source_identity': title,
            'version_or_url': 'https://www.bjut.edu.cn/example.htm',
            'locator': 'p1', 'excerpt': body}


def test_pack_finds_a_year_fact_without_a_full_date():
    pack = answer_pack.build_answer_pack(
        '北京工业大学创建于哪一年？', '北京工业大学',
        ['创建年份'], [_record('北京工业大学简介', '北京工业大学创建于1960年，是一所以工为主的高校。')])
    assert pack['covered_items'] == ['创建年份']
    assert pack['items'][0]['supports'][0]['support_text'].find('1960') >= 0


def test_pack_rejects_a_different_document_type():
    pack = answer_pack.build_answer_pack(
        '2026年硕士招生章程中MBA的工作经验年限？', '2026年硕士研究生招生章程',
        ['本科毕业人员需要的工作经验年限'],
        [_record('2026年硕士研究生招生公告', '本科毕业人员需要的工作经验年限为3年。')])
    assert pack['covered_items'] == []
    assert pack['items'][0]['missing_reason'] == 'document_type_or_version_mismatch'


def test_pack_rejects_a_different_notice_version_for_a_deadline():
    pack = answer_pack.build_answer_pack(
        '通知（四）本次统计截止时间？', '审核情况通知（四）',
        ['本次统计截止时间'],
        [_record('审核情况通知（三）', '本次统计数据截至2026年10月20日22:00。')])
    assert pack['covered_items'] == []
    assert pack['items'][0]['missing_reason'] == 'document_type_or_version_mismatch'


def test_pack_keeps_deadline_purposes_apart():
    body = ('网上报名截止时间为2026年10月24日22:00。'
            '本次统计数据截至2026年10月24日12:00。')
    pack = answer_pack.build_answer_pack(
        '通知（四）的报名截止和统计截止分别是？', '审核情况通知（四）',
        ['网上报名截止时间', '本次统计截止时间'],
        [_record('审核情况通知（四）', body)])
    assert set(pack['covered_items']) == {'网上报名截止时间', '本次统计截止时间'}
    by_item = {row['item']: row for row in pack['items']}
    assert '22:00' in by_item['网上报名截止时间']['supports'][0]['support_text']
    assert '12:00' in by_item['本次统计截止时间']['supports'][0]['support_text']


def test_pack_does_not_use_a_related_page_as_support():
    pack = answer_pack.build_answer_pack(
        '2026和2027章程的培养校区表述？', '2026和2027年硕士研究生招生章程',
        ['两版对培养校区的表述变化'],
        [_record('北京工业大学2026年硕士研究生招生章程', '教育硕士赴中学参加教育实习启动会。')])
    assert pack['covered_items'] == []
    assert pack['items'][0]['missing_reason'] == 'no_supporting_sentence'


def test_pack_degree_is_the_one_scoping_the_document():
    query = ('2026年硕士研究生招生章程中，本科毕业或已获硕士、博士学位的人员'
             '分别需要几年工作经验？')
    assert answer_pack._query_degree(query) == '硕士'
    assert answer_pack._document_reject(
        query, '北京工业大学2026年硕士研究生招生章程') is None


def test_pack_unknowns_are_deterministic_and_do_not_invent_an_answer():
    pack = answer_pack.build_answer_pack('问题？', '通知（四）', ['本次统计截止时间'], [])
    notes = answer_pack.pack_unknowns(pack)
    assert len(notes) == 1
    assert '待核实' in notes[0]
    assert '2026' not in json.dumps(pack, ensure_ascii=False)



def test_pack_work_experience_years_are_not_calendar_dates():
    body = (
        "（二）报考1251工商管理（MBA）、1252公共管理（MPA）、045101教育管理专业学位"
        "硕士研究生招生考试的人员，须符合下列条件：本科毕业后有3年以上工作经验；"
        "或获得国家承认的高职（专科）毕业学历或本科结业后，达到与大学本科毕业同等学力"
        "并有5年以上工作经验；或获得硕士、博士研究生学历或学位后有2年以上工作经验。"
    )
    items = [
        "本科毕业人员的工作经验年限要求",
        "高职（专科）毕业人员的工作经验年限要求",
        "本科结业人员的工作经验年限要求",
        "已获硕士或博士学位人员的工作经验年限要求",
    ]
    pack = answer_pack.build_answer_pack(
        "2026年硕士研究生招生章程中MBA、MPA、教育管理专业的工作经验要求",
        "北京工业大学2026年硕士研究生招生章程中MBA、MPA、教育管理专业的工作经验要求",
        items,
        [_record("北京工业大学2026年硕士研究生招生章程", body)],
    )
    assert answer_pack._kind(items[0]) == "experience"
    assert set(pack["covered_items"]) == set(items)
    assert all(row["missing_reason"] is None for row in pack["items"])
