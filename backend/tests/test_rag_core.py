from pathlib import Path
from decimal import Decimal
import os, shutil, tempfile

from persistence import rag_budget
from persistence.rag_budget import initialize, RagBudget, BudgetError
import json
from types import SimpleNamespace

from agent import rag_agent
from integrations.llm_client import ModelError
from agent.rag_agent import _compact_citations, _document_lookup_request, _explicit_web_request, _firecrawl_query, _local_subqueries, _multi_document_request, _official_url, _official_markdown_links, _page_year, _requested_pdf_page, _valid_official_page, _parse_json, _strip_inline_citation_markers
from security.rag_consent import document_allowed, init_schema, set_consent
from persistence.storage import get_document


def test_budget_survives_reopening_and_settles_actual_cost(tmp_path, monkeypatch):
    path = tmp_path / 'budget.sqlite3'
    initialize(path, 'test-run')
    monkeypatch.setenv('BJUT_RAG_BUDGET_DB', str(path))
    monkeypatch.setenv('BJUT_RAG_RUN_ID', 'test-run')
    first = RagBudget()
    request = first.reserve('model', 'plan', payload_bytes=1000, max_output_tokens=100)
    first.settle(request, input_tokens=100, output_tokens=50)
    reopened = RagBudget(path, 'test-run').snapshot()
    assert reopened['model_requests'] == 1
    assert reopened['limits_enforced'] is False
    assert reopened['remaining']['model_requests'] is None
    assert reopened['cost_yuan_reserved_or_actual'] == '0.0006'


def test_file_consent_is_required_only_in_rag_batch_and_reversible(tmp_path, monkeypatch):
    from persistence.storage import init_db
    from ingestion.file_import import FileImportService
    db = tmp_path / 'bjut.sqlite3'
    init_db(db)
    from documents.document_status import init_status_schema as init_status
    init_status(db)
    service = FileImportService(db)
    preview = service.preview('synthetic.txt', ('合成公开资料，仅用于验证资料授权与撤销。' * 8).encode('utf-8'), '合成资料')
    result = service.confirm(preview['preview_id'])
    monkeypatch.setenv('BJUT_RAG_BUDGET_DB', str(tmp_path / 'budget.sqlite3'))
    init_schema(db)
    document = get_document(db, result['document_id'])
    assert document and document['source_kind'] == 'file'
    assert not document_allowed(db, document)
    set_consent(db, document['id'], document['content_fingerprint'], True)
    assert document_allowed(db, document)
    set_consent(db, document['id'], document['content_fingerprint'], False)
    assert not document_allowed(db, document)


def test_firecrawl_only_accepts_https_bjut_hosts():
    assert _official_url('https://bjut.edu.cn/a')
    assert _official_url('https://yanzhao.bjut.edu.cn/a')
    assert not _official_url('http://yanzhao.bjut.edu.cn/a')
    assert not _official_url('https://bjut.edu.cn.evil.example/a')
    assert not _official_url('https://127.0.0.1/a')


def test_firecrawl_error_pages_cannot_become_citations():
    assert not _valid_official_page({'markdown':'您访问的页面未找到'}, {'title':'404错误提示','statusCode':200}, '您访问的页面未找到')
    assert not _valid_official_page({'markdown':'error'}, {'title':'章程','statusCode':404}, '正文')
    assert _valid_official_page({'markdown':'正文内容'}, {'title':'硕士招生章程','statusCode':200}, '正文内容')


def test_web_intent_requires_a_cue_or_a_user_url():
    assert _explicit_web_request('请在官网搜索2027年章程')
    assert not _explicit_web_request('我想知道北京工业大学的硕士研究生招生章程')


def test_agent_prompt_sets_friendly_markdown_answer_style():
    assert '信息查询小助理' in rag_agent.SYSTEM
    assert 'text字段必须使用Markdown' in rag_agent.SYSTEM
    assert '必须用Markdown列表' in rag_agent.SYSTEM
    assert '用户询问报名条件、资格、要求等多个明确类别时' in rag_agent.SYSTEM
    assert '### 考生个人道德层面要求' in rag_agent.SYSTEM
    assert '### 学历与学业要求方面' in rag_agent.SYSTEM
    prompt_source = Path(rag_agent.__file__).read_text(encoding='utf-8')
    assert prompt_source.count('用户询问报名条件、资格、要求等多个明确类别时') == 2
    assert '检索过程说明' in rag_agent.SYSTEM


def test_answer_text_does_not_duplicate_structured_citation_markers():
    assert _strip_inline_citation_markers('在职定向就业人员报考[L1]。 [1]') == '在职定向就业人员报考。'


def test_broad_document_request_is_lookup_but_detail_and_summary_are_answers():
    assert _document_lookup_request('我想知道北京工业大学的硕士研究生招生章程')
    assert _document_lookup_request('帮我找一下1105报考点公告')
    assert not _document_lookup_request('请总结2027年硕士研究生招生章程')
    assert not _document_lookup_request('2027年章程如何限定非全日制报考对象？')


def test_explicit_pdf_page_is_preserved_as_a_retrieval_constraint():
    assert _requested_pdf_page('上传的PDF第2页说明招生计划吗？')==2
    assert _requested_pdf_page('第3页PDF里写了什么？')==3
    assert _requested_pdf_page('TXT第2页写了什么？') is None


def test_admission_year_is_taken_from_the_official_page_title_first():
    assert _page_year('北京工业大学2027年硕士研究生招生章程','2026年页面更新')==2027
    assert _page_year('北工大研究生招生网','北京工业大学2027年硕士研究生招生章程')==2027
    assert _page_year('北工大研究生招生网','通用招生信息') is None


def test_only_real_official_links_are_extracted_from_search_page_markdown():
    links=_official_markdown_links('[北京工业大学2027年硕士研究生招生章程](/info/1707/18191.htm) [外站](https://evil.example/x)','https://yanzhao.bjut.edu.cn/sszs.htm')
    assert links==[('北京工业大学2027年硕士研究生招生章程','https://yanzhao.bjut.edu.cn/info/1707/18191.htm')]


def test_firecrawl_query_uses_only_a_topic_phrase_from_the_user_question():
    question='请在北京工业大学官网搜索2027年硕士研究生招生章程，并总结非全日制学习方式接受对象。'
    assert _firecrawl_query(question)=='2027年硕士研究生招生章程'


def test_only_cited_sources_are_returned_with_compact_ids():
    sources=[{'citation_id':1,'origin':'local'},{'citation_id':4,'origin':'external'}]
    paragraphs=[{'text':'answer','source_ids':[4]}]
    kept,remapped=_compact_citations(sources,paragraphs)
    assert kept==[{'citation_id':1,'origin':'external'}]
    assert remapped[0]['source_ids']==[1]


def test_multi_document_question_is_split_into_its_original_clauses():
    question='请综合两份资料：2027年硕士研究生招生章程如何限定非全日制报考对象？1105报考点公告规定的报名费缴纳时间和适用范围是什么？'
    assert _multi_document_request(question)
    assert _local_subqueries(question)==[
        '2027年硕士研究生招生章程如何限定非全日制报考对象',
        '1105报考点公告规定的报名费缴纳时间和适用范围是什么',
    ]
    assert _local_subqueries('2027年招生章程是什么')==[]


def test_model_json_parser_accepts_fenced_json_without_weakening_citations():
    data = _parse_json('```json\n{"paragraphs":[],"unknowns":[]}\n```')
    assert data == {'paragraphs': [], 'unknowns': []}


def test_rag_limits_can_be_enabled_for_a_separate_capability_check(tmp_path, monkeypatch):
    monkeypatch.setattr(rag_budget, 'LIMITS_ENFORCED', True)
    path = tmp_path / 'budget.sqlite3'
    monkeypatch.setitem(rag_budget.POLICY, 'max_model_requests', 1)
    initialize(path, 'cap-test')
    budget = RagBudget(path, 'cap-test')
    budget.reserve('model', 'test', payload_bytes=1, max_output_tokens=1)
    try:
        budget.reserve('model', 'test', payload_bytes=1, max_output_tokens=1)
    except Exception as exc:
        assert getattr(exc, 'code', None) == 'rag_budget_exhausted'
    else:
        raise AssertionError('request over enabled cap should be rejected')
    assert RagBudget(path, 'cap-test').snapshot()['limits_enforced'] is True


def test_demo_limits_are_disabled_but_cumulative_usage_is_still_recorded(tmp_path):
    path = tmp_path / 'budget.sqlite3'
    initialize(path, 'uncapped-test')
    budget = RagBudget(path, 'uncapped-test')
    assert rag_budget.LIMITS_ENFORCED is False
    for _ in range(200):
        budget.reserve('model', 'test', payload_bytes=1, max_output_tokens=1)
    over_cost = budget.reserve('model', 'large-cost-test', payload_bytes=100_000_000, max_output_tokens=1)
    budget.settle(over_cost, input_tokens=100_000_000, output_tokens=1)
    for _ in range(301):
        budget.reserve('embedding', 'test', payload_bytes=1, units=1)
    for _ in range(20):
        budget.reserve('firecrawl_search', 'test', payload_bytes=1, credits=2)
    for _ in range(60):
        budget.reserve('firecrawl_read', 'test', payload_bytes=1, credits=1)
    reopened = RagBudget(path, 'uncapped-test').snapshot()
    assert reopened['limits_enforced'] is False
    assert reopened['model_requests'] == 201
    assert reopened['embedding_requests'] == 301
    assert reopened['embedding_items'] == 301
    assert reopened['firecrawl_searches'] == 20
    assert reopened['firecrawl_reads'] == 60
    assert reopened['firecrawl_credits'] == 100
    assert Decimal(reopened['cost_yuan_reserved_or_actual']) > Decimal('10')
    assert all(value is None for value in reopened['remaining'].values())


def test_no_evidence_is_reported_without_a_generated_answer(tmp_path, monkeypatch):
    path=tmp_path/'budget.sqlite3'; initialize(path,'empty-test')
    monkeypatch.setenv('BJUT_RAG_BUDGET_DB',str(path)); monkeypatch.setenv('BJUT_RAG_RUN_ID','empty-test')
    monkeypatch.setattr(rag_agent.Settings,'load',lambda:SimpleNamespace(model='mock-model',base_url='https://unused.invalid',api_key='unused'))
    monkeypatch.setattr(rag_agent,'search',lambda *args,**kwargs:{'status':'no_results','hits':[],'retrieval_mode':'bm25'})
    replies=iter([
      ({'role':'assistant','tool_calls':[{'id':'local-1','function':{'name':'local_search','arguments':'{"query":"公开问题"}'}}]},'tool_calls',{}),
      ({'role':'assistant','content':json.dumps({'paragraphs':[],'unknowns':['没有找到相关依据']},ensure_ascii=False)},'stop',{}),
      ({'role':'assistant','content':json.dumps({'paragraphs':[],'unknowns':['没有找到相关依据']},ensure_ascii=False)},'stop',{}),
    ])
    monkeypatch.setattr(rag_agent,'_model_call',lambda *args,**kwargs:next(replies))
    result=rag_agent.ask('一个资料里没有的问题',tmp_path/'unused.sqlite3')
    assert result['status']=='insufficient' and not result['paragraphs'] and not result['sources']


def test_model_failure_never_exposes_a_draft_answer(tmp_path, monkeypatch):
    path=tmp_path/'budget.sqlite3'; initialize(path,'failure-test')
    monkeypatch.setenv('BJUT_RAG_BUDGET_DB',str(path)); monkeypatch.setenv('BJUT_RAG_RUN_ID','failure-test')
    monkeypatch.setattr(rag_agent.Settings,'load',lambda:SimpleNamespace(model='mock-model',base_url='https://unused.invalid',api_key='unused'))
    monkeypatch.setattr(rag_agent,'_model_call',lambda *args,**kwargs:(_ for _ in ()).throw(ModelError('model_unavailable')))
    result=rag_agent.ask('请回答一个问题',tmp_path/'unused.sqlite3')
    assert result['status']=='error' and result['error_code']=='model_unavailable'
    assert not result['paragraphs'] and not result['sources']


def test_firecrawl_failure_never_exposes_an_unverified_answer(tmp_path, monkeypatch):
    path=tmp_path/'budget.sqlite3'; initialize(path,'web-failure-test')
    monkeypatch.setenv('BJUT_RAG_BUDGET_DB',str(path)); monkeypatch.setenv('BJUT_RAG_RUN_ID','web-failure-test')
    monkeypatch.setattr(rag_agent.Settings,'load',lambda:SimpleNamespace(model='mock-model',base_url='https://unused.invalid',api_key='unused'))
    monkeypatch.setattr(rag_agent,'search',lambda *args,**kwargs:{'status':'no_results','hits':[],'retrieval_mode':'bm25'})
    replies=iter([
      ({'role':'assistant','tool_calls':[{'id':'local-1','function':{'name':'local_search','arguments':'{"query":"公开问题"}'}}]},'tool_calls',{}),
      ({'role':'assistant','tool_calls':[{'id':'web-1','function':{'name':'web_search','arguments':'{"query":"公开问题"}'}}]},'tool_calls',{}),
    ])
    monkeypatch.setattr(rag_agent,'_model_call',lambda *args,**kwargs:next(replies))
    monkeypatch.setattr(rag_agent,'_firecrawl',lambda *args,**kwargs:(_ for _ in ()).throw(ModelError('firecrawl_unavailable')))
    result=rag_agent.ask('请搜索校外无关新闻',tmp_path/'unused.sqlite3')
    assert result['status']=='error' and result['error_code']=='firecrawl_unavailable'
    assert not result['paragraphs'] and not result['sources']


def test_firecrawl_budget_cap_is_returned_as_a_safe_model_error(monkeypatch):
    monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED','true') # Mock reserve rejects before any network.
    monkeypatch.setattr(rag_agent,'_env',lambda name:'dummy-test-key')
    class Exhausted:
        def reserve(self,*args,**kwargs): raise BudgetError('rag_budget_exhausted')
    try:
        rag_agent._firecrawl(Exhausted(),'search',{'query':'public query'},2)
    except ModelError as exc:
        assert exc.code=='rag_budget_exhausted'
    else:
        raise AssertionError('exhausted Firecrawl budget should fail closed')
