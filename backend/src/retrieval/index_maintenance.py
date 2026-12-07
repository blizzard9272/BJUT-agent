"""Local, crash-recoverable index maintenance. No document text in receipts."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from threading import local
from time import monotonic, sleep
from zipfile import BadZipFile

import numpy as np

_held = local()


def directory(target):
    from core.paths import runtime_root
    key = sha256(os.path.normcase(str(Path(target).resolve())).encode()).hexdigest()[:24]
    path = runtime_root() / 'retrieval' / key
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def maintenance_lock(target, *, wait=True):
    """OS releases the lock on process death; nesting in a builder is safe."""
    path = directory(target) / 'maintenance.lock'
    held = getattr(_held, 'paths', set())
    if path in held:
        yield
        return
    with path.open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0'); stream.flush()
        deadline = monotonic() + 600
        while True:
            try:
                stream.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if not wait or monotonic() >= deadline:
                    raise BlockingIOError('dense_maintenance_busy') from None
                sleep(.05)
        _held.paths = held | {path}
        try:
            yield
        finally:
            _held.paths = held
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def write_status(target, **value):
    path = directory(target) / 'status.json'
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(json.dumps(value).encode())
            stream.flush(); os.fsync(stream.fileno()); stream.close()
            temporary.replace(path)
        finally:
            stream.close(); temporary.unlink(missing_ok=True)


@contextmanager
def vector_cache(target):
    connection = sqlite3.connect(directory(target) / 'vectors.sqlite3')
    try:
        connection.execute('CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, vector BLOB NOT NULL, checksum TEXT NOT NULL)')
        connection.commit()
        yield connection
    finally:
        connection.close()


def cached_vector(connection, key, dimensions):
    row = connection.execute('SELECT vector,checksum FROM vectors WHERE key=?', (key,)).fetchone()
    if not row or sha256(key.encode() + row[0]).hexdigest() != row[1]:
        return None
    vector = np.frombuffer(row[0], dtype=np.float32).copy()
    if (vector.shape != (dimensions,) or not np.isfinite(vector).all()
            or not np.isclose(np.linalg.norm(vector), 1, atol=1e-5)):
        return None
    return vector


def cache_batch(connection, keys, vectors):
    with connection:
        for key, vector in zip(keys, vectors):
            raw = np.asarray(vector, dtype=np.float32).tobytes()
            connection.execute('INSERT OR REPLACE INTO vectors VALUES(?,?,?)',
                               (key, raw, sha256(key.encode() + raw).hexdigest()))


def status(target):
    from retrieval.evidence_retrieval import configuration, _manifest, _load_index, index_path
    from retrieval.search import eligible_documents, IndexUnavailable, VERSION
    from persistence.storage import connect
    cfg = configuration(target)
    if not cfg:
        return {'status': 'disabled', 'reason': 'dense_not_configured'}
    try:
        receipt = json.loads((directory(target) / 'status.json').read_text('utf-8'))
    except (OSError, ValueError):
        receipt = {}
    try:
        with maintenance_lock(target, wait=False):
            pass
    except BlockingIOError:
        return {**receipt, 'status': 'building', 'reason': 'dense_index_updating'}
    from integrations.embedding_client import dense_provider
    provider = cfg.get('dense_provider', dense_provider())
    if receipt.get('provider', 'local') != provider:
        receipt = {}
    if receipt.get('status') == 'building':
        return {**receipt, 'status': 'interrupted', 'reason': 'dense_update_interrupted'}
    try:
        with closing(connect(target)) as connection:
            connection.execute('BEGIN')
            state = connection.execute('SELECT * FROM retrieval_state WHERE id=1').fetchone()
            documents = eligible_documents(connection, metadata_only=True)
            if (not state or state['status'] != 'ready' or state['version'] != VERSION
                    or json.loads(state['manifest']) != {str(k): v['content_fingerprint'] for k, v in documents.items()}):
                raise IndexUnavailable('stale')
            ids_now = [row[0] for row in connection.execute('SELECT id FROM chunks ORDER BY id')]
    except (IndexUnavailable, sqlite3.Error, ValueError, TypeError):
        return {**receipt, 'status': 'stale', 'bm25_status': 'stale',
                'reason': receipt.get('reason') or 'dense_sources_changed'}
    if provider == 'bailian':
        from retrieval.cloud_retrieval import index_status
        return index_status(target, state)
    try:
        path = index_path(); stat = path.stat()
        manifest, ids, _ = _load_index(path, (stat.st_size, stat.st_mtime_ns))
        if (manifest != _manifest(state, configuration(target).get('model_digest', ''))
                or ids.tolist() != ids_now):
            raise ValueError('stale')
    except (OSError, ValueError, KeyError, TypeError, BadZipFile):
        return {**receipt, 'status': 'degraded', 'bm25_status': 'ready',
                'reason': receipt.get('reason') or 'dense_index_not_ready'}
    if receipt.get('status') == 'degraded':
        return {**receipt, 'bm25_status': 'ready'}
    return {**receipt, 'status': 'ready', 'bm25_status': 'ready', 'reason': None}


def retry(target):
    from retrieval.search import load_snapshot, build_index, prepare_embeddings, IndexUnavailable
    with maintenance_lock(target):
        try:
            load_snapshot(target, validate_scope=True)
        except IndexUnavailable:
            return build_index(target)
        return {'status': 'ready', 'embedding': prepare_embeddings(target)}
