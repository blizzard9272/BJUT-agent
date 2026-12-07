"""Post-capture cleaning with unchanged originals, citations and image anchors."""
from contextlib import closing
import json

import pytest

from ingestion.notice_cleaning import clean_notice, for_document
from ingestion.ingestion import DocumentInput, import_documents
from persistence.storage import connect, get_document
from retrieval import search
from documents import media_binding


TITLE = '全国大学生创新创业大赛圆满落幕'
HEADER = ('首次发布时间：2026-12-02 17:10:39\n最新发布时间：2026-12-02 17:19:46\n'
          '发布部门：信息科学技术学院\n阅读人数：153')
PROSE = '2026年11月29日，全国大学生创新创业大赛圆满落幕，学校代表队获得一等奖。'
FOOTER = '信息科学技术学院\n2026年12月2日'
CREDITS = '文字：孙某 摄影：魏某 编辑：刘某 审核：张某、董某'
NAV = '上一篇：【继续教育】培训项目\n下一篇：【物光科协】仪器方面取得突破'


def article():
    return '\n\n'.join([TITLE, HEADER, PROSE, '国赛获奖名单', FOOTER, CREDITS, NAV])


def test_metadata_extraction_and_discarded_roles_not_saved_as_metadata():
    raw = article()
    cleaned = clean_notice(raw, TITLE)
    assert cleaned.body == raw
    assert cleaned.clean_body == PROSE + '\n\n国赛获奖名单'
    assert cleaned.metadata == {'title': TITLE, 'first_published_at': '2026-12-02 17:10:39',
        'latest_published_at': '2026-12-02 17:19:46', 'publishing_department': '信息科学技术学院',
        'read_count': 153, 'signing_unit': '信息科学技术学院', 'signed_at': '2026-12-02'}
    assert not any('孙某' in str(value) or '培训项目' in str(value) for value in cleaned.metadata.values())
    for _, start, end, text in cleaned.spans():
        assert raw[start:end] == text


def test_mixed_paragraph_retains_exact_original_ranges_without_rejoining_noise():
    raw = TITLE + '\n' + HEADER + '\n' + PROSE + '\n' + CREDITS
    cleaned = clean_notice(raw, TITLE)
    chunks = list(search.paragraphs(raw, cleaning=cleaned))
    assert [chunk[0] for chunk in chunks] == [PROSE]
    assert chunks[0][1] == '正文第1段'
    segments = media_binding.document_segments(raw, title=TITLE)
    assert len(segments) == 1
    assert raw[segments[0]['char_start']:segments[0]['char_end']] == PROSE


def test_business_conditions_dates_departments_and_person_lists_are_preserved():
    raw = ('申请条件如下：\n\n①申请人须于2026年12月2日前向信息科学技术学院提交材料。\n\n'
           '②审核：提交材料后进行资格审核，三个工作日内公布结果。\n\n'
           '发布部门：各学院须在报名结束后汇总材料。\n\n'
           '获奖名单：张某、董某\n\n2026年12月2日')
    cleaned = clean_notice(raw, '报名通知')
    assert cleaned.clean_body == raw
    assert cleaned.excluded == []
    indexed = '\n'.join(text for text, *_ in search.paragraphs(raw, cleaning=cleaned))
    assert '①' in indexed and '②审核' in indexed


@pytest.mark.parametrize('header', ['首次发布时间：2026-02-30', '阅读人数：未知',
    '发布部门：信息学院，负责审核申请材料。', '首次发布时间：2026-12-02 25:10:00'])
def test_unparseable_or_business_metadata_is_not_silently_removed(header):
    raw = header + '\n\n' + PROSE
    assert clean_notice(raw, TITLE).clean_body == raw


def test_same_line_header_fields_and_wrapped_navigation():
    raw = ('标题：' + TITLE + '\n首次发布时间：2026-12-02 17:10:39 发布部门：信息科学技术学院 阅读人数：1,234人\n\n'
           + PROSE + '\n\n上一篇：\n旧通知的标题\n下一篇：\n另一条通知')
    cleaned = clean_notice(raw, TITLE)
    assert cleaned.clean_body == PROSE
    assert cleaned.metadata['read_count'] == 1234


@pytest.mark.parametrize('credits', ['文字、摄影：李某 编辑：刘某；审核：张某',
    '（拍照、撰稿、编辑：杨某 审核：王某）', '（文字：李某；制作：孙某；',
    '文字 图片：吴某', '审核人：李某、袁某'])
def test_compound_credit_labels_and_signature_before_attachments(credits):
    raw = '\n\n'.join([TITLE, HEADER, PROSE, credits, FOOTER, '附件：', '附件1 获奖学生名单'])
    cleaned = clean_notice(raw, TITLE)
    assert credits not in cleaned.clean_body
    assert cleaned.metadata['signed_at'] == '2026-12-02'
    assert cleaned.clean_body == '\n\n'.join([PROSE, '附件：', '附件1 获奖学生名单'])


def test_file_pages_are_not_subject_to_web_notice_template_rules():
    raw = article()
    result = for_document({'source_kind': 'file', 'title': TITLE, 'body': raw})
    assert result.clean_body == raw and result.excluded == []


def test_registration_header_and_repeated_title_keep_business_identifier():
    raw = TITLE + '\n\n' + HEADER.replace('阅读人数：153', '会议备案编号：JZBA-20261085\n阅读人数：153') + '\n\n' + TITLE + '\n\n' + PROSE
    result = clean_notice(raw, TITLE)
    assert '会议备案编号：JZBA-20261085' in result.clean_body
    assert '阅读人数' not in result.clean_body and TITLE not in result.clean_body.splitlines()
    assert PROSE in result.clean_body


def test_isolated_necessary_person_name_remains_indexable():
    raw = '本表所列会议各项安排请以实际通知为准。\n\n李建荣\n\n党政办公室\n\n2026年7月20日'
    result = clean_notice(raw, '会议安排')
    chunks = list(search.paragraphs(raw, cleaning=result))
    assert any(text == '李建荣' and terms for text, _, _, terms in chunks)
    assert all(text in raw for text, *_ in chunks)


def test_normal_reader_consumes_original_metadata_as_citable_evidence(tmp_path, monkeypatch):
    from agent.evidence_reader import read_selected
    from agent.section_read import validate_read
    monkeypatch.setattr(search, 'prepare_embeddings', lambda *a: {'status': 'disabled'})
    monkeypatch.delenv('BJUT_RUNTIME_FILE', raising=False)
    (tmp_path/'runtime').mkdir()
    monkeypatch.setenv('BJUT_RUNTIME_ROOT', str(tmp_path/'runtime'))
    target = tmp_path/'metadata-reader.sqlite3'
    from persistence import portal_store
    monkeypatch.setattr(portal_store, 'get_notice', lambda *args: None)
    data = DocumentInput(title=TITLE, body=article(), url='https://www.bjut.edu.cn/metadata-reader.htm')
    ident = import_documents([data], target)[0]['id']
    search.build_index(target)
    _, documents, rows, _ = search.load_snapshot(target)
    selected = [(0, 0, 1., documents[ident], rows[0])]
    _, reads, receipt = read_selected('由哪个部门发布，首次什么时候发布？', target, selected, rows,
                                      ['发布部门', '首次发布时间'])
    metadata_reads = [r for r in reads.values() if r['strategy'] == 'document_metadata']
    assert metadata_reads and any('发布部门：信息科学技术学院' in r['excerpt'] for r in metadata_reads)
    assert any('首次发布时间：2026-12-02 17:10:39' in r['excerpt'] for r in metadata_reads)
    assert all('首次发布时间' not in r['body'] for r in rows)
    for read in reads.values():
        validate_read(read, target)
        assert data.body[read['offset']:read['end']] == read['excerpt']
    assert receipt['characters'] <= 12000


def test_index_rebuild_preserves_original_and_unrelated_chunk_ids(tmp_path, monkeypatch):
    (tmp_path/'runtime').mkdir()
    monkeypatch.setenv('BJUT_RUNTIME_ROOT', str(tmp_path/'runtime'))
    monkeypatch.delenv('BJUT_RUNTIME_FILE', raising=False)
    monkeypatch.setattr(search, 'prepare_embeddings', lambda *a: {'status': 'disabled'})
    target = tmp_path/'cleaning.sqlite3'
    data = DocumentInput(title=TITLE, body=article(), url='https://www.bjut.edu.cn/cleaning-test.htm')
    ident = import_documents([data], target)[0]['id']
    search.build_index(target)
    with closing(connect(target)) as c:
        before = [dict(row) for row in c.execute('SELECT * FROM chunks ORDER BY id')]
    assert before and all(row['body'] in data.body for row in before)
    assert all(not any(noise in row['body'] for noise in ['阅读人数', '首次发布时间', '文字：', '上一篇']) for row in before)
    assert all('正文第3段' in row['locator'] or '正文第4段' in row['locator'] for row in before)
    saved = get_document(target, ident)
    assert saved['body'] == data.body and saved['content_fingerprint'] == data.fingerprint()
    hit = search.make_hit(before[0], saved, 1)
    assert hit['document_metadata']['first_published_at'] == '2026-12-02 17:10:39'
    assert '首次发布时间' not in hit['excerpt']
    paths = list((tmp_path/'runtime').rglob('*.private.json'))
    assert paths and json.loads(paths[0].read_text('utf-8'))['metadata']['read_count'] == 153
    extra = DocumentInput(title='另一份通知', body='另一份通知的正文内容保持完整，申请人应提交真实材料。', url='https://www.bjut.edu.cn/cleaning-other.htm')
    import_documents([extra], target)
    search.build_index(target)
    with closing(connect(target)) as c:
        after = {row['id']: dict(row) for row in c.execute('SELECT * FROM chunks')}
    assert all(after[row['id']] == row for row in before)
    search.load_snapshot(target)


def test_detail_exposes_metadata_and_clean_body_without_replacing_original(tmp_path):
    from fastapi.testclient import TestClient
    from api.application import create_app
    target = tmp_path/'detail.sqlite3'
    data = DocumentInput(title=TITLE, body=article(), url='https://www.bjut.edu.cn/cleaning-detail.htm')
    ident = import_documents([data], target)[0]['id']
    with TestClient(create_app(target)) as client:
        response = client.get(f'/api/documents/{ident}')
    assert response.status_code == 200
    saved = response.json()
    assert saved['body'] == data.body
    assert saved['cleaning']['metadata']['read_count'] == 153
    assert saved['cleaning']['clean_body'] == PROSE + '\n\n国赛获奖名单'
