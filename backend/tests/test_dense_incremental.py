"""Synthetic only: actual chunking, storage, embedding protocol and publication."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
import time

import httpx
import numpy as np
import pytest

from ingestion.ingestion import DocumentInput, import_documents
from persistence.storage import connect
from retrieval import evidence_retrieval as dense, index_maintenance as maintenance, search


def document(number=1, count=4):
    return DocumentInput(title=f'合成测试资料{number}', url=f'https://www.bjut.edu.cn/synthetic/{number}.htm',
                         body='\n\n'.join(f'合成资料{number}第{i}项：图书借阅办理时间为每周三下午，编号{number * 100 + i}。' for i in range(count)))


@pytest.fixture
def local(tmp_path, monkeypatch):
    target = tmp_path / 'synthetic.sqlite3'
    monkeypatch.setenv('BJUT_RUNTIME_ROOT', str(tmp_path))
    runtime = tmp_path / 'runtime.json'
    runtime.write_text(json.dumps({'target': str(target), 'evidence_retrieval': {'model_digest': 'a' * 64}}))
    monkeypatch.setenv('BJUT_RUNTIME_FILE', str(runtime))
    monkeypatch.setattr('integrations.local_retrieval.require_personal', lambda target: None)
    requests = []
    behavior = {'fail_at': None, 'model_digest': 'a' * 64}
    def transport(request):
        if request.url.path == '/api/tags':
            return httpx.Response(200, json={'models': [{'name': dense.EMBED_MODEL, 'digest': behavior['model_digest']}]})
        assert str(request.url) == dense.ENDPOINT + '/api/embed'
        assert dense.loopback_embedding.get()
        payload = json.loads(request.content)
        requests.extend(payload['input'])
        if behavior['fail_at'] and len(requests) >= behavior['fail_at']:
            return httpx.Response(503)
        vectors = []
        for text in payload['input']:
            rng = np.random.default_rng(int.from_bytes(sha256(text.encode()).digest()[:8], 'big'))
            vectors.append(rng.normal(size=payload['dimensions']).tolist())
        return httpx.Response(200, json={'model': dense.EMBED_MODEL, 'embeddings': vectors})
    original = httpx.Client
    monkeypatch.setattr(dense.httpx, 'Client', lambda **kwargs: original(transport=httpx.MockTransport(transport), **kwargs))
    import_documents([document()], target)
    yield target, requests, behavior
    dense._load_index.cache_clear()


def matrix():
    path = dense.index_path(); stat = path.stat()
    return dense._load_index(path, (stat.st_size, stat.st_mtime_ns))


def modify(target, number=1, old='每周三', new='每周五'):
    with closing(connect(target)) as c, c:
        row = c.execute('SELECT * FROM documents WHERE id=?', (number,)).fetchone()
        updated = DocumentInput(title=row['title'], body=row['body'].replace(old, new, 1),
                                url=row['url'], published_at=row['published_at'])
        c.execute('UPDATE documents SET body=?,content_fingerprint=? WHERE id=?',
                  (updated.body, updated.fingerprint(), number))


def test_incremental_full_equivalence_and_citations(local):
    target, requests, _ = local
    reports = {'initial': search.build_index(target)['embedding']}
    assert reports['initial']['computed'] == 4
    reports['unchanged'] = search.build_index(target)['embedding']
    assert reports['unchanged']['computed'] == 0
    assert reports['unchanged']['reused'] == 4
    previous_ids = matrix()[1].copy()
    modify(target)
    reports['partial'] = search.build_index(target)['embedding']
    assert (reports['partial']['computed'], reports['partial']['reused']) == (1, 3)
    state, docs, rows, _ = search.load_snapshot(target)
    assert not set(previous_ids).intersection(row['id'] for row in rows)
    assert all(row['document_fingerprint'] == docs[row['document_id']]['content_fingerprint'] for row in rows)
    assert all(row['body'] in docs[row['document_id']]['body'] and row['locator'] for row in rows)
    import_documents([document(2, 2)], target)
    reports['added'] = search.build_index(target)['embedding']
    assert (reports['added']['computed'], reports['added']['reused']) == (2, 4)
    before = matrix()[2].copy()
    state, docs, rows, _ = search.load_snapshot(target)
    queries = ['图书借阅时间', '每周五下午', '编号201']
    cfg = dense.configuration(target)
    def retrieve():
        return [dense.recall(q, docs, rows, state, [r['id'] for r in rows], cfg)[0] for q in queries]
    incremental = retrieve()
    reports['full'] = dense.prepare_index(target, force=True)
    np.testing.assert_array_equal(before, matrix()[2])
    assert retrieve() == incremental
    assert reports['full']['computed'] == 6
    output = Path(os.environ['BJUT_RUNTIME_ROOT']) / 'metrics.json'
    output.write_text(json.dumps(reports, indent=2))
    print(json.dumps(reports))


@pytest.mark.parametrize('operation', ['disable', 'delete'])
def test_exclusion_and_empty_index(local, operation):
    target, requests, _ = local
    search.build_index(target)
    with closing(connect(target)) as c, c:
        if operation == 'delete':
            c.execute('DELETE FROM chunks')
        c.execute('UPDATE documents SET enabled=0' if operation == 'disable' else 'DELETE FROM documents')
    with pytest.raises(search.IndexUnavailable):
        search.load_snapshot(target, validate_scope=True)
    result = search.build_index(target)['embedding']
    assert result['chunks'] == result['computed'] == 0
    assert matrix()[1].tolist() == []
    assert maintenance.status(target)['status'] == 'ready'


def test_failure_retry_retains_completed_batches(local):
    target, requests, behavior = local
    import_documents([document(2, 20)], target)
    behavior['fail_at'] = 17
    result = search.build_index(target)
    assert result['status'] == 'ready' and result['embedding']['status'] == 'degraded'
    assert maintenance.status(target)['reason'] == 'dense_update_failed'
    behavior['fail_at'] = None
    requests.clear()
    result = maintenance.retry(target)['embedding']
    assert result['computed'] == len(requests) == 8
    assert result['reused'] == 16
    assert maintenance.status(target)['status'] == 'ready'


def test_concurrent_change_never_publishes_old_generation(local, monkeypatch):
    target, _, _ = local
    search.build_index(target)
    old_bytes = dense.index_path().read_bytes()
    entered, resume = Event(), Event()
    original = dense._embed
    def paused(client, texts, **kwargs):
        entered.set()
        assert resume.wait(10)
        return original(client, texts, **kwargs)
    monkeypatch.setattr(dense, '_embed', paused)
    modify(target)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(search.build_index, target)
        assert entered.wait(10)
        assert maintenance.status(target)['status'] == 'building'
        modify(target, old='每周五', new='每周六')
        second = pool.submit(search.build_index, target)
        assert dense.index_path().read_bytes() == old_bytes
        resume.set()
        assert first.result()['embedding']['status'] == 'degraded'
        assert second.result()['embedding']['status'] == 'ready'
    assert maintenance.status(target)['status'] == 'ready'


def test_process_death_releases_lock_and_retry_reuses(local):
    target, _, _ = local
    search.build_index(target)
    script = '''import sys,time
from retrieval.index_maintenance import maintenance_lock,write_status
with maintenance_lock(sys.argv[1]):
 write_status(sys.argv[1],status='building',phase='dense')
 print('locked',flush=True)
 time.sleep(60)
'''
    child = subprocess.Popen([sys.executable, '-c', script, str(target)], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == 'locked'
        assert maintenance.status(target)['status'] == 'building'
    finally:
        child.kill(); child.wait(timeout=10)
    assert maintenance.status(target)['status'] == 'interrupted'
    result = maintenance.retry(target)['embedding']
    assert result['computed'] == 0 and result['reused'] == 4


def test_input_spec_change_invalidates_cache(local, monkeypatch):
    target, requests, _ = local
    search.build_index(target)
    monkeypatch.setattr(dense, 'INPUT_SPEC', {**dense.INPUT_SPEC, 'version': 'raw-body-v2'})
    assert dense.prepare_index(target)['computed'] == 4
    with maintenance.vector_cache(target) as c, c:
        c.execute("UPDATE vectors SET checksum='corrupt'")
    # A still-current, fully validated archive can repair the cache without inference.
    assert dense.prepare_index(target)['computed'] == 0


def test_file_save_and_replacement_use_shared_index(local):
    from ingestion.file_import import FileImportService
    from ingestion.file_update import FileUpdateService
    target, _, _ = local
    service = FileImportService(target)
    preview = service.preview('synthetic.txt', document(3).body.encode())
    result = service.confirm(preview['preview_id'])
    assert result['index_status'] == 'ready'
    updates = FileUpdateService(target)
    revised = document(3).body.replace('每周三', '每周五', 1)
    preview = updates.preview(result['document_id'], 'synthetic.txt', revised.encode())
    result = updates.confirm(preview['preview']['preview_id'])
    assert result['semantic_status'] == 'ready'
    receipt = maintenance.status(target)
    assert (receipt['computed'], receipt['reused']) == (1, 7)


def test_status_api_and_retry(local):
    from fastapi.testclient import TestClient
    from api.application import create_app
    target, _, _ = local
    with TestClient(create_app(target)) as client:
        assert client.get('/api/index-status').json()['status'] == 'stale'
        response = client.post('/api/index-status/retry')
        assert response.status_code == 200
        assert response.json()['status'] == 'ready'


def test_model_and_dimension_invalidate_cache(local, monkeypatch):
    target, _, behavior = local
    search.build_index(target)
    behavior['model_digest'] = 'b' * 64
    assert search.prepare_embeddings(target)['reason'] == 'dense_model_mismatch'
    assert maintenance.status(target)['reason'] == 'dense_model_mismatch'
    runtime = Path(os.environ['BJUT_RUNTIME_FILE'])
    config = json.loads(runtime.read_text())
    config['evidence_retrieval']['model_digest'] = 'b' * 64
    runtime.write_text(json.dumps(config))
    assert dense.prepare_index(target)['computed'] == 4
    monkeypatch.setattr(dense, 'DIMENSIONS', 32)
    assert dense.prepare_index(target)['computed'] == 4
    assert matrix()[2].shape == (4, 32)


def test_legacy_archive_adoption_requires_exact_snapshot(local):
    target, _, _ = local
    search.build_index(target)
    manifest, ids, vectors = matrix()
    manifest = {k: v for k, v in manifest.items() if k != 'input_spec'}
    manifest['matrix_digest'] = dense._matrix_digest(ids, vectors)
    np.savez(dense.index_path(), manifest=json.dumps(manifest), ids=ids, vectors=vectors)
    dense._load_index.cache_clear()
    with maintenance.vector_cache(target) as c, c:
        c.execute('DELETE FROM vectors')
    result = dense.prepare_index(target)
    assert result['computed'] == 0 and result['reused'] == 4
    with maintenance.vector_cache(target) as c, c:
        c.execute('DELETE FROM vectors')
    modify(target)
    assert search.build_index(target)['embedding']['computed'] == 4


@pytest.mark.parametrize('portal_enabled', [False, True])
def test_cloud_composition_allows_material_writes_with_portal_switch(local, monkeypatch, portal_enabled):
    """Exercise the actual main ASGI composition, not only the shared API."""
    from types import SimpleNamespace
    from fastapi import APIRouter
    from fastapi.testclient import TestClient
    from core.paths import Paths
    import main
    target, _, _ = local
    home = target.parent
    frontend = home / 'frontend'; frontend.mkdir()
    (frontend / 'build-info.json').write_text(json.dumps({'version': '0.1.0'}))
    (frontend / 'index.html').write_text('<html>synthetic</html>')
    version = home / 'VERSION'; version.write_text('0.1.0')
    runtime = {'target': str(target), 'generation_mode': 'cloud', 'rag_budget_run_id': 'P33-synthetic',
               'portal_access': {'enabled': portal_enabled, 'manage_process': portal_enabled, 'automatic_sync': False},
               'evidence_retrieval': dense.configuration(target)}
    paths = SimpleNamespace(state=home, target=target, version_file=version, frontend=frontend, runtime=runtime)
    monkeypatch.setattr(Paths, 'load', lambda: paths)
    monkeypatch.setattr('security.cloud_scope.configuration', lambda target: {'deployment':'managed_local'})
    monkeypatch.setattr('security.cloud_scope.settings', lambda target: SimpleNamespace(model='synthetic',base_url='https://synthetic.invalid'))
    monkeypatch.setattr('persistence.postgres_store.configuration', lambda target: {'url':'postgresql://127.0.0.1:55433/synthetic','database':'synthetic'})
    monkeypatch.setattr('security.personal_network.install', lambda *args, **kwargs: None)
    monkeypatch.setattr('agent.personal_graph.install', lambda: None)
    monkeypatch.setattr('agent.personal_graph.bind_service', lambda service: None)
    calls=[]
    class Service:
        def __init__(self,*args): self.assets=SimpleNamespace(close=lambda:None)
        def ensure_index(self): return maintenance.retry(target)
        def startup(self,**kwargs): calls.append(kwargs); self.ensure_index()
        def shutdown(self): pass
    monkeypatch.setattr('ingestion.p33_service.PersonalService', Service)
    monkeypatch.setattr('api.p33_api.make_router', lambda *args: APIRouter())
    monkeypatch.setattr('api.asset_api.make_router', lambda *args: APIRouter())
    monkeypatch.setattr('api.asset_api.install_read_guard', lambda *args: None)
    monkeypatch.setattr('api.conversation_api.install', lambda *args: None)
    def synthetic_fetch(fetcher, url):
        content=''.join('<p>'+part+'</p>' for part in document(17).body.split('\n\n'))
        return url, ('<meta charset="utf-8"><article><h1>合成官网导入验收</h1>'+content+'</article>').encode()
    monkeypatch.setattr('ingestion.web_import.ArticleFetcher.read', synthetic_fetch)
    with TestClient(main.create_app()) as client:
        assert client.get('/api/runtime').json()['portal_collection_enabled'] is portal_enabled
        preview=client.post('/api/file-imports/preview', params={'filename':'synthetic.txt'}, content=document(9).body.encode(), headers={'content-type':'application/octet-stream'})
        assert preview.status_code == 200, preview.text
        saved=client.post('/api/file-imports/previews/'+preview.json()['preview_id']+'/confirm')
        assert saved.status_code == 200, saved.text
        did=saved.json()['document_id']
        changed=client.post(f'/api/file-updates/documents/{did}/preview',params={'filename':'synthetic.txt'}, content=document(9).body.replace('每周三','每周五',1).encode(), headers={'content-type':'application/octet-stream'})
        assert changed.status_code == 200, changed.text
        confirmed=client.post('/api/file-updates/previews/'+changed.json()['preview']['preview_id']+'/confirm')
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()['semantic_status']=='ready'
        assert client.post('/api/index-status/retry').json()['status']=='ready'
        assert client.post(f'/api/file-updates/documents/{did}/retry-index').status_code==200
        imported=client.post('/api/document-imports/preview',json={'url':document(17).url})
        assert imported.status_code==200,imported.text
        confirmed=client.post('/api/document-imports/previews/'+imported.json()['preview_id']+'/confirm')
        assert confirmed.status_code==200,confirmed.text
        assert confirmed.json()['index_status']=='ready'
        # Scope override remains forbidden when a policy is present (covered by
        # the separate SpaceMiddleware tests); retired APIs remain retired here.
        assert client.post('/api/faqs').status_code==410
    assert bool(calls) is portal_enabled


def test_portal_disabled_by_configuration_before_transport(local):
    from integrations.portal_client import PortalClient, PortalError
    target, _, _ = local
    path=Path(os.environ['BJUT_RUNTIME_FILE'])
    runtime=json.loads(path.read_text())
    runtime.update(generation_mode='cloud',portal_access={'enabled':False,'manage_process':False,'automatic_sync':False})
    path.write_text(json.dumps(runtime))
    with pytest.raises(PortalError) as error:
        PortalClient(target.parent/'no-token').call('connect')
    assert error.value.code=='portal_disabled'


def test_existing_budget_policy_requires_exact_deployment_pin(local, monkeypatch):
    from persistence import rag_budget as budget
    from contextlib import contextmanager
    from types import SimpleNamespace
    target,_,_=local
    row={'run_id':'P33-existing','policy_json':'{"model":"old-model","max_cost_yuan":"10.00"}'}
    class Connection:
        def execute(self,*args): return SimpleNamespace(fetchone=lambda:row)
        def close(self): pass
    monkeypatch.setattr(budget,'_db',lambda path:Connection())
    guard=object.__new__(budget.RagBudget);guard.path=target;guard.run_id='P33-existing'
    with pytest.raises(budget.BudgetError): guard._verify()
    path=Path(os.environ['BJUT_RUNTIME_FILE']);runtime=json.loads(path.read_text())
    runtime.update(rag_budget_run_id=guard.run_id,rag_budget_policy_sha256=sha256(row['policy_json'].encode()).hexdigest())
    path.write_text(json.dumps(runtime));guard._verify()
    row['policy_json']='{"model":"old-model","max_cost_yuan":"20.00"}'
    with pytest.raises(budget.BudgetError): guard._verify()
    row['run_id']='P33-other'
    with pytest.raises(budget.BudgetError): guard._verify()


def test_budget_refusal_before_store_initialization_is_a_response(local, monkeypatch):
    from agent import rag_graph, rag_agent
    from persistence.rag_budget import BudgetError
    from types import SimpleNamespace
    target,_,_=local
    monkeypatch.setattr('integrations.local_model.route',lambda target:None)
    monkeypatch.setattr(rag_agent.Settings,'load',lambda:SimpleNamespace(model='synthetic'))
    monkeypatch.setattr(rag_graph,'is_postgres',lambda target:True)
    def refused(*args): raise BudgetError('rag_budget_unavailable')
    monkeypatch.setattr(rag_agent,'RagBudget',refused)
    result=rag_graph._ask('synthetic',target,[],request_id=None,thread_id=None,explicit_retry=False)
    assert result['error_code']=='rag_budget_unavailable'


def test_website_import_and_update(local):
    from ingestion.web_import import ImportService
    from ingestion.web_update import UpdateService
    target, _, _ = local
    class Fetcher:
        body = document(5).body
        def read(self, url):
            paragraphs = ''.join(f'<p>{p}</p>' for p in self.body.split('\n\n'))
            return url, f'<html><meta charset="utf-8"><article><h1>合成官网通知</h1>{paragraphs}</article></html>'.encode()
    fetcher = Fetcher()
    service = ImportService(target, fetcher=fetcher)
    preview = service.preview(document(5).url)
    result = service.confirm(preview['preview_id'])
    assert result['index_status'] == 'ready'
    fetcher.body = fetcher.body.replace('每周三', '每周五', 1)
    updates = UpdateService(target, fetcher=fetcher)
    preview = updates.check(result['document_id'])
    result = updates.confirm(preview['preview']['preview_id'])
    assert result['semantic_status'] == 'ready'
    assert maintenance.status(target)['computed'] == 1


def test_inactive_asset_versions_excluded(local):
    target, _, _ = local
    import_documents([document(2), document(3)], target)
    with closing(connect(target)) as c, c:
        parent = c.execute('SELECT content_fingerprint FROM documents WHERE id=1').fetchone()[0]
        c.execute('CREATE TABLE p33_assets(id TEXT, current_version TEXT, parent_document_id INTEGER, parent_fingerprint TEXT)')
        c.execute('CREATE TABLE p33_asset_versions(id TEXT, asset_id TEXT, child_document_id INTEGER, status TEXT, parent_fingerprint TEXT, parent_status_revision INTEGER)')
        c.execute('INSERT INTO p33_assets VALUES(?,?,?,?)', ('asset', 'new', 1, parent))
        c.executemany('INSERT INTO p33_asset_versions VALUES(?,?,?,?,?,?)',
                      [('old', 'asset', 2, 'ready', parent, 0), ('new', 'asset', 3, 'ready', parent, 0)])
    assert search.build_index(target)['documents'] == 2
    assert set(search.load_snapshot(target)[1]) == {1, 3}
    modify(target)
    assert search.build_index(target)['documents'] == 1
    assert set(search.load_snapshot(target)[1]) == {1}


def test_portal_processing_uses_dense_not_legacy(local, monkeypatch):
    from ingestion.p33_service import PersonalService
    from ingestion.processing_service import ProcessingManager
    from types import SimpleNamespace
    target, _, behavior = local
    service = object.__new__(PersonalService)
    service.target = target
    manager = object.__new__(ProcessingManager)
    manager.service = service
    manager.repo = SimpleNamespace(resolve_catalogue_stage=lambda *args: None)
    events = []
    manager.record_event = lambda **kwargs: events.append(kwargs)
    monkeypatch.setattr('retrieval.hybrid_search.prepare_index', lambda *a: pytest.fail('legacy embedding used'))
    assert manager.index('synthetic-run', changed=True) == {'keyword': 'ready', 'vector': 'ready'}
    modify(target)
    behavior['fail_at'] = 1
    assert manager.index('synthetic-run-2', changed=True)['vector'] == 'degraded'
    assert events[-1]['reason'] == 'dense_update_failed'
    behavior['fail_at'] = None
    assert service.ensure_index()['embedding']['status'] == 'ready'


def test_failed_atomic_publish_retains_previous_index(local, monkeypatch):
    target, _, _ = local
    search.build_index(target)
    previous = dense.index_path().read_bytes()
    modify(target)
    original = Path.replace
    def fail_publish(path, destination):
        if destination == dense.index_path():
            raise OSError('synthetic rename failure')
        return original(path, destination)
    monkeypatch.setattr(Path, 'replace', fail_publish)
    assert search.build_index(target)['embedding']['status'] == 'degraded'
    assert dense.index_path().read_bytes() == previous
    state, docs, rows, _ = search.load_snapshot(target)
    _, metadata = dense.recall('图书借阅', docs, rows, state, [r['id'] for r in rows], dense.configuration(target))
    assert metadata['mode'] == 'bm25_chunk'
    assert metadata['embedding_error'] == 'dense_index_stale'
    monkeypatch.setattr(Path, 'replace', original)
    assert maintenance.retry(target)['embedding']['computed'] == 0


def test_invalid_candidate_never_replaces_valid_index(local, monkeypatch):
    target, _, _ = local
    search.build_index(target)
    previous = dense.index_path().read_bytes()
    original = dense._embed
    monkeypatch.setattr(dense, '_embed', lambda client, texts: np.zeros((len(texts), dense.DIMENSIONS), dtype=np.float32))
    with pytest.raises(ValueError, match='dense_index_invalid'):
        dense.prepare_index(target, force=True)
    assert dense.index_path().read_bytes() == previous
    monkeypatch.setattr(dense, '_embed', original)
    assert dense.prepare_index(target)['computed'] == 0
