import hashlib
import json
import re

import pytest

from agent import rag_agent as a
from agent import web_passage
from agent.personal_graph import install, uninstall
from integrations.llm_client import ModelError

URL = 'https://yanzhao.bjut.edu.cn/info/1707/17812.htm'
QUERY = '2026年北工大硕士研究生招生网上报名时间是几号？'


def _filler(topic, size):
    line = '本章说明' + topic + '的具体安排与注意事项，考生应按学校当年公布的要求准备材料并按时办理相关手续。'
    body = line * (size // len(line) + 1)
    return '\n\n'.join(body[i:i + 60] for i in range(0, min(len(body), size), 60))


def page():
    parts = [
        '北京工业大学2026年硕士研究生招生章程',
        '发布日期：2025年10月8日',
        '一、培养目标',
        _filler('培养目标', 3200),
        '二、报考条件',
        _filler('报考条件', 3400),
        '三、网上报名',
        '预报名时间为2025年9月24日至9月27日，每天9:00-22:00。',
        '正式报名时间为2025年10月5日至10月25日，每天9:00-22:00。',
        '四、网上确认',
        '网上确认时间由各报考点所在省级教育招生考试机构确定并公布。',
        '五、初试',
        '初试时间为2025年12月20日至21日。',
    ]
    return '\n\n'.join(parts)


def test_long_page_selection_reaches_a_late_registration_section():
    body = page()
    assert body.index('正式报名时间') > 4000
    picked = web_passage.select(body, QUERY)
    assert picked['mode'] == 'selected'
    assert picked['complete'] is False
    assert '正式报名时间' in picked['text']
    assert '10月25日' in picked['text']
    assert '每天9:00-22:00' in picked['text']
    assert max(span[0] for span in picked['spans']) > 4000


def test_published_date_and_registration_labels_are_not_mixed():
    body = page()
    picked = web_passage.select(body, QUERY)
    for block in picked['text'].split('\n\n'):
        if '正式报名时间' in block:
            assert '发布日期' not in block
            assert '预报名' not in block
        if '发布日期' in block:
            assert '报名时间' not in block
    assert '预报名时间为2025年9月24日' in picked['text']
    assert '正式报名时间为2025年10月5日' in picked['text']


def test_selected_text_verifies_against_its_raw_offsets_only():
    body = page()
    picked = web_passage.select(body, QUERY)
    assert web_passage.verify(body, picked['text'], picked['spans']) is True
    tampered = body.replace('10月25日', '11月25日', 1)
    assert web_passage.verify(tampered, picked['text'], picked['spans']) is False
    assert web_passage.verify(body, picked['text'], [[0, 200]]) is False


def test_short_page_is_a_complete_read():
    short = '标题\n\n正文很短，只有一句话。'
    picked = web_passage.select(short, QUERY)
    assert picked['mode'] == 'complete' and picked['complete'] is True
    assert picked['spans'] == [[0, len(short)]]


def test_uncovered_topic_is_reported_as_unmatched_not_absent():
    body = page()
    picked = web_passage.select(body, '复试差额比例是多少？')
    assert web_passage.covers(picked['text'], '复试差额比例是多少？') is False
    assert picked['mode'] in {'selected', 'unmatched'}


def test_compound_answer_can_cite_both_items_from_one_page(monkeypatch):
    _stub_read(monkeypatch, page())
    query = '2026年北工大硕士研究生网上报名和初试时间分别是什么时候？'
    state = _state(query=query)
    update = a.execute_tool(state, None, FakeBudget(), 'read_url', {'url': URL})
    external = update['external']
    source = external['E:' + URL][1]
    assert '初试时间为2025年12月20日至21日' in source['excerpt']
    assert {item['key']: item['covered'] for item in source['_reading']['items']} == {
        '网上报名时间': True, '初试时间': True}
    state = _state(query=query, external=external)
    state['answer'] = json.dumps({'paragraphs': [
        {'text': '网上报名时间为2025年10月5日至10月25日；初试时间为2025年12月20日至21日。',
         'citations': ['E1']}], 'unknowns': []}, ensure_ascii=False)
    result = a.validate_answer(state, None, FakeBudget(), 'mock')
    assert result['status'] == 'ok'
    assert '初试时间为2025年12月20日至21日' in result['sources'][0]['excerpt']


def _stub_read(monkeypatch, body):
    def fake(budget, kind, payload, credits):
        return ({'success': True, 'data': {'markdown': body,
                                           'metadata': {'title': '2026年硕士研究生招生章程',
                                                        'sourceURL': URL, 'statusCode': 200}}}, credits)
    monkeypatch.setattr(a, '_firecrawl', fake)


def _state(**changes):
    state = {'request_id': 'b' * 32,
             'query': QUERY,
             'explicit_web': True,
             'query_urls': [URL],
             'provided_urls': [],
             'local': {},
             'external': {},
             'expanded_reads': {},
             'url_map': {},
             'read_cache': {},
             'external_only': False,
             'hits': [],
             'model_calls': 1,
             'usage_total': {'prompt_tokens': 1, 'completion_tokens': 1},
             'tool_names': ['read_url'],
             'searched_local_queries': [],
             'latest_local_year': None,
             'requested_year': 2026,
             'searches': 1,
             'reads': 0,
             'web_notice': '',
             'force_finalize': False}
    state.update(changes)
    return state


class FakeBudget:
    path = None

    def __init__(self):
        self.rows = []

    def reserve(self, *args, **kwargs):
        self.rows.append(kwargs)
        return 'r'

    def settle(self, *args, **kwargs):
        return None

    def uncertain(self, *args, **kwargs):
        return None

    def snapshot(self):
        return {'status': 'ok', 'firecrawl_searches': 1, 'firecrawl_reads': 1,
                'firecrawl_credits': 3, 'model_requests': 0}


def test_read_url_keeps_offsets_and_marks_partial_coverage(monkeypatch):
    _stub_read(monkeypatch, page())
    state = _state()
    update = a.execute_tool(state, None, FakeBudget(), 'read_url', {'url': URL})
    src = update['external']['E:' + URL][1]
    assert update['output']['coverage']['complete'] is False
    assert '正式报名时间' in update['output']['body']
    assert src['_spans'] and src['_reading']['page_characters'] == len(src['_text'])
    assert web_passage.verify(src['_text'], src['excerpt'], src['_spans']) is True


def test_citation_is_verified_against_selected_passage(monkeypatch):
    _stub_read(monkeypatch, page())
    state = _state()
    update = a.execute_tool(state, None, FakeBudget(), 'read_url', {'url': URL})
    external = update['external']
    state = _state(external=external)
    answer = json.dumps({'paragraphs': [{'text': '正式报名时间为2025年10月5日至10月25日。',
                                         'citations': ['E1']}], 'unknowns': []}, ensure_ascii=False)
    state['answer'] = answer
    result = a.validate_answer(state, None, FakeBudget(), 'mock')
    assert result['status'] == 'ok'
    assert result['sources'][0]['url'] == URL
    # Rewriting the stored body (and its digest) must invalidate the citation.
    src = external['E:' + URL][1]
    broken = src['_text'].replace('10月25日', '11月25日', 1)
    src['_text'] = broken
    src['_body'] = broken
    src['_sha256'] = hashlib.sha256(broken.encode()).hexdigest()
    with pytest.raises(ValueError):
        a.validate_answer(state, None, FakeBudget(), 'mock')


def test_partial_web_evidence_is_not_marked_complete(monkeypatch):
    _stub_read(monkeypatch, page())
    install()
    try:
        state = _state()
        update = a.execute_tool(state, None, FakeBudget(), 'read_url', {'url': URL})
        state.update(update)
        result = a.prepare_evidence(state, None)
        row = result['evidence'][0]
        assert row['complete_read'] is False
        assert row['read_scope'] == 'official_web_section'
        assert row['coverage']['complete'] is False
    finally:
        uninstall()


def test_compound_question_keeps_a_section_for_each_item():
    query = '2026年北工大硕士研究生网上报名和初试时间分别是什么时候？'
    result = web_passage.select(page(), query)
    assert [item['key'] for item in result['items']] == ['网上报名时间', '初试时间']
    assert all(item['covered'] for item in result['items'])
    assert '正式报名时间为2025年10月5日至10月25日' in result['text']
    assert '初试时间为2025年12月20日至21日' in result['text']
    assert result['sections'] >= 2
    assert web_passage.verify(page(), result['text'], result['spans'])


def test_missing_item_is_reported_uncovered_without_stopping_others():
    query = '2026年北工大硕士研究生的报名时间、初试时间和复试时间分别是什么时候？'
    result = web_passage.select(page(), query)
    by_key = {item['key']: item['covered'] for item in result['items']}
    assert by_key == {'网上报名时间': True, '初试时间': True, '复试': False}
    assert '正式报名时间' in result['text'] and '初试时间' in result['text']


def test_keyword_without_the_asked_fact_is_not_coverage():
    body = ('# 招生章程\n\n' + _filler('培养目标', 4200) + '\n\n## 五、初试\n\n'
            '初试科目及参考书目以学科专业目录为准。\n\n## 六、复试\n\n复试安排另行通知。')
    result = web_passage.select(body, '2026年北工大硕士研究生初试时间是什么时候？')
    assert result['items'][0]['key'] == '初试时间'
    assert result['items'][0]['covered'] is False


def test_single_question_is_not_expanded_into_subitems():
    query = '2026年北工大硕士研究生招生网上报名时间是几号？'
    result = web_passage.select(page(), query)
    assert [item['key'] for item in result['items']] == ['网上报名时间']
    assert result['items'][0]['covered'] is True
    assert '正式报名时间为2025年10月5日至10月25日' in result['text']


def test_uncovered_item_is_reselected_from_the_saved_body_without_a_new_fetch():
    body = page()
    prefix = body[:150]
    external = {'E:' + URL: ('E1', {
        'origin': 'external', 'source_kind': 'web', 'title': '2026年硕士研究生招生章程',
        'url': URL, 'admission_year': 2026, 'excerpt': prefix, 'locator': '北工大官网网页正文',
        'collected_at': '2026-01-01T00:00:00+00:00', '_body': body,
        '_sha256': hashlib.sha256(body.encode()).hexdigest(), '_text': body, '_spans': [[0, 150]],
        '_reading': {'mode': 'selected', 'complete': False, 'sections': 1,
                     'page_characters': len(body),
                     'items': [{'key': '网上报名时间', 'covered': True, 'spans': [[0, 150]]},
                               {'key': '初试时间', 'covered': False, 'spans': []}]}})}
    state = _state(external=external, web_enabled=True, answer='', fail='',
                   query='2026年北工大硕士研究生网上报名和初试时间分别是什么时候？')
    prepared = a.prepare_evidence(state, None)
    row = prepared['evidence'][0]
    assert '初试时间为2025年12月20日至21日' in row['excerpt']
    assert {item['key']: item['covered'] for item in row['coverage']} == {'网上报名时间': True, '初试时间': True}
    source = external['E:' + URL][1]
    assert web_passage.verify(body, source['excerpt'], source['_spans']) is True


def test_registration_and_pre_registration_share_one_supporting_paragraph():
    body=('无关背景材料。'*1000+'\n\n网上报名时间为2026年10月15日至24日；'
          '网上预报名时间为2026年10月9日至12日，每天9:00至22:00。\n\n其他说明。')
    result=web_passage.select(body,'网上报名和预报名分别是什么日期？')
    assert {item['key']:item['covered'] for item in result['items']}=={
        '网上报名时间':True,'预报名时间':True}
    assert web_passage.verify(body,result['text'],result['spans'])


def test_bare_initial_exam_in_compound_time_question_is_not_lost():
    items=web_passage.items_for('报名、预报名和初试分别是什么日期、每天什么时段？')
    assert '初试时间' in {item['key'] for item in items}
    assert '初试时间' not in {item['key'] for item in web_passage.items_for('初试科目有哪些？')}


def _saved_time_page(body):
    return ('E1',{'origin':'external','source_kind':'web','title':'合成招生通知','url':URL,
        'locator':'官网正文','collected_at':'2026-11-08','excerpt':body[:40],
        '_body':body,'_text':body,'_sha256':hashlib.sha256(body.encode()).hexdigest(),
        '_spans':[[0,40]],'_reading':{'complete':False,'items':[]}})


def test_active_cloud_evidence_wrapper_reselects_every_original_question_item():
    body=page()+'\n\n网上预报名时间为2025年10月1日至4日，每天9:00至22:00。'
    query='网上报名、预报名和初试分别是什么日期？'
    state=_state(query=query,original_query=query,expanded_reads={},
                 external={'E:'+URL:_saved_time_page(body)})
    # A narrowed tool query must not overwrite the user's remaining questions.
    state['web_items']=[{'key':'网上报名时间','words':('网上报名',),'kind':'date'}]
    install()
    try:
        result=a.prepare_evidence(state,None)
        coverage=result['evidence'][0]['coverage']['items']
        assert {x['key']:x['covered'] for x in coverage}=={
            '网上报名时间':True,'预报名时间':True,'初试时间':True}
        assert '初试时间为2025年12月20日至21日' in result['evidence'][0]['excerpt']
        source=state['external']['E:'+URL][1]
        assert web_passage.verify(source['_text'],source['excerpt'],source['_spans'])
    finally:uninstall()


def test_tampered_saved_page_is_rejected_before_reselection():
    state=_state(query='网上报名和初试时间是什么？',
                 external={'E:'+URL:_saved_time_page('网上报名时间为2025年10月5日至25日。')})
    state['external']['E:'+URL][1]['_body']+='篡改'
    with pytest.raises(ModelError):a.refresh_web_evidence(state)


def test_fee_deadline_separated_by_a_comma_from_its_subject_is_found():
    body = ('（四）网上支付报考费\n\n'
            '选择本考点的考生，提交网报信息后，须于网上报名截止时间（10月27日22:00）前，'
            '以“网上支付”方式缴纳初试费，请考生务必于网上报名期间支付初试费，逾期不接受补缴费。')
    items = [{'key': '初试费最晚缴纳时间',
              'words': ('初试费最晚缴纳时间',), 'kind': 'date'}]
    picked = web_passage.select(body, '初试费最晚何时缴纳？', items=items)
    assert {item['key']: item['covered'] for item in picked['items']} == {
        '初试费最晚缴纳时间': True}


def test_application_condition_is_not_covered_by_registration_paragraph():
    item = {'key': '本科毕业人员报考MBA所需工作经验年限',
            'words': ('本科毕业人员报考MBA所需工作经验年限',), 'kind': 'text'}
    registration = ('一、网上报名\n\n网上报名时间为2025年10月16日至27日。'
                    '考生应在规定时间内登录研招网报名。')
    mba = ('（二）报考1251工商管理（MBA）、1252公共管理（MPA）、'
           '045101教育管理专业学位硕士研究生招生考试的人员，须符合下列条件：'
           '本科毕业后有3年以上工作经验；或获得高职（专科）毕业学历或本科结业后，'
           '达到同等学力并有5年以上工作经验；或获得硕士、博士研究生学历或学位后'
           '有2年以上工作经验。')
    assert web_passage._supported(registration, item) is False
    assert web_passage._supported(mba, item) is True
    picked = web_passage.select(registration + "\n\n" + mba,
                                'MBA报考条件需要几年工作经验？', items=[item])
    assert picked['items'][0]['covered'] is True
