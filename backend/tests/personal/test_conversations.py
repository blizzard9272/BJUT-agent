"""Real PostgreSQL acceptance on an explicitly supplied restored copy."""
import os
from pathlib import Path
import sys
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

HOME = Path(__file__).resolve().parents[1]
from persistence.conversation_store import Conversations, upgrade
from api.conversation_api import install
from agent.rag_state import connect, Store
from integrations.llm_client import ModelError


@pytest.fixture(scope='module')
def target():
    selected = os.environ.get('P33_CONVERSATION_TEST_TARGET')
    if not selected:
        pytest.skip('Explicit restored conversation test target required')
    path = Path(selected).resolve()
    from persistence.postgres_store import configuration
    assert configuration(path)['database'].startswith('bjut_p1_conv_')
    upgrade(path)
    return path


@pytest.fixture
def catalogue(target):
    return Conversations(target)


def prepared(catalogue):
    return catalogue.prepare('Synthetic conversation ' + uuid4().hex[:6], client_token=uuid4().hex)


def settle(target, ids, text='Synthetic answer'):
    row = Store(target).get(ids['request_id'], ids['thread_id'])
    result = {'kind':'qa', 'query':row['query'], 'status':'insufficient', 'message':text,
              'paragraphs':[], 'sources':[], 'unknowns':['Synthetic evidence absent'],
              'retrieval':{'query':row['query'], 'hits':[]}}
    Store(target).completed(ids['request_id'], result)
    return result


def test_schema_repeat_preserves_old_requests(target):
    with connect(target) as c:
        before = c.execute('SELECT count(*) AS n FROM p2_requests').fetchone()['n']
    upgrade(target)
    with connect(target) as c:
        assert c.execute('SELECT count(*) AS n FROM p2_requests').fetchone()['n'] == before


def test_prepare_is_idempotent_even_after_completion(catalogue, target):
    token = uuid4().hex
    first = catalogue.prepare('Synthetic idempotency', client_token=token)
    settle(target, first)
    again = catalogue.prepare('Synthetic idempotency', client_token=token)
    assert (first['request_id'],first['thread_id']) == (again['request_id'],again['thread_id'])
    assert again['reused']
    with pytest.raises(ModelError, match='rag_step_conflict'):
        catalogue.prepare('Different synthetic question', client_token=token)


def test_parallel_prepare_deduplicates_first_question(catalogue):
    token = uuid4().hex
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(lambda _:catalogue.prepare('Synthetic double click', client_token=token), range(2)))
    assert rows[0]['request_id'] == rows[1]['request_id']


def test_pending_blocks_new_question(catalogue):
    ids = prepared(catalogue)
    with pytest.raises(ModelError, match='conversation_previous_pending'):
        catalogue.prepare('Synthetic second', ids['thread_id'], uuid4().hex)


def test_history_order_pagination_and_read_only(catalogue, target, monkeypatch):
    first = prepared(catalogue); settle(target, first)
    second = catalogue.prepare('Synthetic second turn', first['thread_id'], uuid4().hex); settle(target, second)
    monkeypatch.setattr('agent.rag_agent.ask', lambda *a, **k: pytest.fail('GET must never infer'))
    page = catalogue.turns(first['thread_id'], limit=1)
    assert [row['turn_no'] for row in page['items']] == [2]
    older = catalogue.turns(first['thread_id'], before=page['next_cursor'], limit=1)
    assert [row['turn_no'] for row in older['items']] == [1]
    assert older['items'][0]['result']['message'] == 'Synthetic answer'
    assert Conversations(target).turns(first['thread_id']) == catalogue.turns(first['thread_id'])


def test_rename_revision_and_remove_preserve_receipts(catalogue, target):
    ids = prepared(catalogue); settle(target, ids)
    meta = catalogue.turns(ids['thread_id'])['conversation']
    catalogue.edit(ids['thread_id'], meta['revision'], title='Synthetic renamed')
    with pytest.raises(ModelError, match='conversation_conflict'):
        catalogue.edit(ids['thread_id'], meta['revision'], title='Stale update')
    meta = catalogue.turns(ids['thread_id'])['conversation']
    assert meta['title'] == 'Synthetic renamed'
    catalogue.edit(ids['thread_id'], meta['revision'], delete=True)
    with pytest.raises(ModelError, match='rag_thread_unknown'):
        catalogue.turns(ids['thread_id'])
    with pytest.raises(ModelError, match='rag_thread_unknown'):
        catalogue.run('Synthetic question', ids['thread_id'], ids['request_id'])
    assert Store(target).get(ids['request_id'], ids['thread_id'])['status'] == 'done'


def test_run_and_delete_exclude_each_other(catalogue):
    ids = prepared(catalogue)
    meta = catalogue.turns(ids['thread_id'])['conversation']
    with catalogue.lease(ids['thread_id']):
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(ModelError, match='rag_thread_busy'):
                pool.submit(catalogue.edit, ids['thread_id'], meta['revision'], delete=True).result()


def test_cross_thread_request_rejected(catalogue):
    first = prepared(catalogue); second = prepared(catalogue)
    with pytest.raises(ModelError, match='rag_request_unknown'):
        catalogue.run('Synthetic', first['thread_id'], second['request_id'])


def test_stale_policy_request_is_not_returned(catalogue, target):
    ids = prepared(catalogue)
    with connect(target) as c:
        c.execute('UPDATE p3_request_spaces SET policy_revision=policy_revision+1 WHERE request_id=%s', (ids['request_id'],))
    with pytest.raises(ModelError, match='space_state_stale'):
        catalogue.turns(ids['thread_id'])


def test_expired_run_not_automatically_retried(catalogue, target, monkeypatch):
    ids = prepared(catalogue)
    with connect(target) as c:
        c.execute("UPDATE p2_requests SET deadline=1,status='running' WHERE request_id=%s", (ids['request_id'],))
    monkeypatch.setattr('agent.rag_agent.ask', lambda *a, **k: pytest.fail('GET must not retry'))
    row = catalogue.turns(ids['thread_id'])['items'][0]
    assert row['status'] == 'expired' and not row['can_retry']
    catalogue.prepare('Synthetic following expired', ids['thread_id'], uuid4().hex)


def test_invalid_sources_hide_answer_and_excerpts(catalogue, target, monkeypatch):
    ids = prepared(catalogue); settle(target, ids, 'Synthetic old private answer')
    def denied(*args, **kwargs): raise ModelError('sources_changed')
    monkeypatch.setattr('agent.rag_graph.validate_sources', denied)
    row = catalogue.turns(ids['thread_id'])['items'][0]
    assert row['sources_valid'] is False and row['result'] is None


def test_http_contracts_validation_and_safe_errors(target):
    app = FastAPI(); install(app, target)
    with TestClient(app) as client:
        assert client.get('/api/p33/conversations?limit=0').status_code == 422
        assert client.get('/api/p33/conversations/bad/turns').status_code == 422
        assert client.get('/api/p33/conversations/' + uuid4().hex + '/turns').status_code == 404
        assert client.post('/api/p33/conversations/requests', json={'query':' ', 'client_token':uuid4().hex}).status_code == 422
        response = client.post('/api/p33/conversations/requests', json={'query':'Synthetic HTTP', 'client_token':uuid4().hex})
        assert response.status_code == 200
        ids = response.json()
        page = client.get('/api/p33/conversations/' + ids['thread_id'] + '/turns')
        assert page.status_code == 200 and page.json()['items'][0]['status'] == 'paused'
        assert 'input_json' not in page.text and 'result_json' not in page.text
        assert client.patch('/api/p33/conversations/' + ids['thread_id'], json={'title':' ', 'revision':1}).status_code == 422


def test_32_request_limit_and_list_cursor(catalogue, target):
    ids = prepared(catalogue)
    for index in range(32):
        if index:
            ids = catalogue.prepare('Synthetic capacity ' + str(index), ids['thread_id'], uuid4().hex)
        settle(target, ids)
    assert catalogue.turns(ids['thread_id'], limit=32)['items'][-1]['turn_no'] == 32
    with pytest.raises(ModelError, match='conversation_turn_limit'):
        catalogue.prepare('Synthetic overflow', ids['thread_id'], uuid4().hex)
    page = catalogue.listing(limit=1)
    older = catalogue.listing(before=page['next_cursor'], limit=1)
    assert page['items'][0]['thread_id'] != older['items'][0]['thread_id']


def test_deleted_conversation_cannot_use_legacy_http_entry(target, catalogue):
    from api.application import create_app
    ids = prepared(catalogue); settle(target, ids)
    meta = catalogue.turns(ids['thread_id'])['conversation']
    catalogue.edit(ids['thread_id'], meta['revision'], delete=True)
    app = create_app(target); install(app, target)
    with TestClient(app) as client:
        response = client.post('/api/agent/ask', json={'query':'Synthetic', **{k:ids[k] for k in ('thread_id','request_id')}})
        assert response.status_code == 404
        response = client.post('/api/agent/requests', json={'query':'Synthetic', 'thread_id':ids['thread_id']})
        assert response.status_code == 404
