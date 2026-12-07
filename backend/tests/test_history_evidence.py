"""History validation is request-local, integrity checked and scoped to cited originals."""
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
import pytest

from retrieval import search as retrieval
from ingestion.ingestion import DocumentInput, import_documents
from documents.file_documents import file_fingerprint
from persistence.storage import connect


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    db = tmp_path / 'history.sqlite3'
    import_documents([DocumentInput(title='合成通知', body='报名时间为十月一日，参加人员为在校学生。',
                                    url='https://www.bjut.edu.cn/test-history')], db)
    raw = '合成附件：提交材料为申请表和本人签名。'.encode()
    (tmp_path / 'uploads').mkdir()
    basename = 'a' * 32 + '.txt'
    (tmp_path / 'uploads' / basename).write_bytes(raw)
    doc = dict(title='合成附件', body=raw.decode(), source_kind='file', url=None,
               published_at=None, file_name='synthetic.txt', file_path=basename,
               file_sha256=sha256(raw).hexdigest(), file_size=len(raw))
    with closing(connect(db)) as c, c:
        c.execute('''INSERT INTO documents(title,body,source_kind,url,published_at,collected_at,
            file_name,file_path,file_sha256,file_size,content_fingerprint)
            VALUES(?,?,'file',NULL,NULL,'2026-11-02',?,?,?,?,?)''',
                  (doc['title'], doc['body'], doc['file_name'], basename,
                   doc['file_sha256'], len(raw), file_fingerprint(doc)))
    monkeypatch.setattr(retrieval, 'prepare_embeddings', lambda *_: {})
    retrieval.build_index(db)
    _, docs, rows, _ = retrieval.load_snapshot(db)
    hits = [retrieval.make_hit(row, docs[row['document_id']], 0, db) for row in rows]
    return db, hits, tmp_path / 'uploads' / basename


def validate(db, hits):
    retrieval.validate_evidence({'hits': hits}, db)


def test_repeated_sources_share_one_snapshot_and_one_original_read(corpus, monkeypatch):
    db, hits, _ = corpus
    snapshots, originals = [], []
    load, read = retrieval._load_snapshot, retrieval.read_original
    def counted_load(*args, **kwargs):
        snapshots.append(1)
        return load(*args, **kwargs)
    def counted_read(document, target):
        originals.append(document['id'])
        return read(document, target)
    monkeypatch.setattr(retrieval, '_load_snapshot', counted_load)
    monkeypatch.setattr(retrieval, 'read_original', counted_read)
    with retrieval.history_evidence_scope():
        validate(db, hits)
        validate(db, hits)
    assert len(snapshots) == 1
    assert originals == [2]


def test_next_request_rechecks_original_bytes(corpus):
    db, hits, original = corpus
    with retrieval.history_evidence_scope():
        validate(db, hits)
    original.write_bytes(b'damaged original')
    with retrieval.history_evidence_scope(), pytest.raises(retrieval.IndexUnavailable):
        validate(db, hits)


def test_inference_validation_phases_do_not_reuse_checks_across_a_model_wait(corpus):
    db,hits,original=corpus
    with retrieval.evidence_validation_scope():
        validate(db,hits)
        validate(db,hits)
    original.write_bytes(b'changed during the simulated model wait')
    with retrieval.evidence_validation_scope(),pytest.raises(retrieval.IndexUnavailable):
        validate(db,hits)


def test_unrelated_original_is_not_read_but_referencing_it_fails(corpus):
    db, hits, original = corpus
    original.write_bytes(b'damaged original')
    with retrieval.history_evidence_scope():
        validate(db, [hits[0]])
        with pytest.raises(retrieval.IndexUnavailable):
            validate(db, [hits[1]])
    # Inference/search keeps its full-corpus check.
    with pytest.raises(retrieval.IndexUnavailable):
        validate(db, [hits[0]])


@pytest.mark.parametrize('field,value', [('excerpt','fabricated'),('document_id',999),
                                       ('status_revision',5),('content_fingerprint','invalid')])
def test_forged_citation_is_rejected_even_after_validated(corpus, field, value):
    db, hits, _ = corpus
    with retrieval.history_evidence_scope():
        validate(db, hits)
        forged = deepcopy(hits[0]); forged[field] = value
        with pytest.raises(retrieval.IndexUnavailable):
            validate(db, [forged])


@pytest.mark.parametrize('mutation', ['body','disabled','chunk','state'])
def test_changes_are_rejected_on_new_history_request(corpus, mutation):
    db, hits, _ = corpus
    with retrieval.history_evidence_scope():
        validate(db, hits)
    sql = {'body':"UPDATE documents SET body='正文被篡改' WHERE id=1",
           'disabled':'UPDATE documents SET enabled=0 WHERE id=1',
           'chunk':"UPDATE chunks SET body='其他引用片段也损坏' WHERE document_id=2",
           'state':"UPDATE retrieval_state SET status='building' WHERE id=1"}[mutation]
    with closing(connect(db)) as c, c:
        c.execute(sql)
    with retrieval.history_evidence_scope(), pytest.raises(retrieval.IndexUnavailable):
        validate(db, [hits[0]])


def test_request_scope_resets_on_exception(corpus):
    db, hits, original = corpus
    with pytest.raises(RuntimeError), retrieval.history_evidence_scope():
        validate(db, hits)
        raise RuntimeError('synthetic failure')
    assert retrieval._history_evidence.get() is None
    original.unlink()
    with retrieval.history_evidence_scope(), pytest.raises(retrieval.IndexUnavailable):
        validate(db, hits)


def test_parallel_readers_have_separate_caches(corpus):
    db, hits, _ = corpus
    def reader(_):
        assert retrieval._history_evidence.get() is None
        with retrieval.history_evidence_scope():
            validate(db, hits)
            return retrieval._history_evidence.get()
    with ThreadPoolExecutor(max_workers=2) as pool:
        caches = list(pool.map(reader, range(2)))
    assert caches[0] is not caches[1]
    assert retrieval._history_evidence.get() is None
