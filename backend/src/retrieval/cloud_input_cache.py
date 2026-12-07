"""Reusable cloud vectors keyed by exact input, separate from version bindings."""
from hashlib import sha256
from pathlib import Path
import sqlite3

import numpy as np


class InputCache:
    def __init__(self, target):
        from persistence.postgres_store import is_postgres
        if is_postgres(target):
            from core.paths import runtime_root
            directory = runtime_root() / 'retrieval' / sha256(str(Path(target).resolve()).encode()).hexdigest()[:24]
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / 'cloud-input-vectors.sqlite3'
        else:
            path = Path(target).with_name(Path(target).name + '.cloud-input-vectors.sqlite3')
        self.connection = sqlite3.connect(path, timeout=30)
        self.connection.execute('''CREATE TABLE IF NOT EXISTS vectors(namespace TEXT,input_sha256 TEXT,
            dimensions INTEGER,vector BLOB,checksum TEXT,PRIMARY KEY(namespace,input_sha256))''')
        self.connection.commit()

    def close(self):
        self.connection.close()

    def commit(self):
        self.connection.commit()

    def get(self, namespace, text, dimensions):
        key = sha256(text.encode()).hexdigest()
        row = self.connection.execute('SELECT dimensions,vector,checksum FROM vectors WHERE namespace=? AND input_sha256=?',
                                      (namespace, key)).fetchone()
        if row is None:
            return None
        size, raw, checksum = row
        vector = np.frombuffer(raw, dtype=np.float32).copy()
        if (size != dimensions or vector.shape != (dimensions,) or not np.isfinite(vector).all()
                or not np.isclose(np.linalg.norm(vector), 1, atol=1e-5)
                or checksum != sha256(namespace.encode() + key.encode() + raw).hexdigest()):
            return None
        return vector

    def put(self, namespace, text, vector, dimensions):
        vector = np.asarray(vector, dtype=np.float32)
        if vector.shape != (dimensions,) or not np.isfinite(vector).all() or not np.isclose(np.linalg.norm(vector), 1, atol=1e-5):
            raise ValueError('embedding_cache_invalid')
        key = sha256(text.encode()).hexdigest();raw = vector.tobytes()
        self.connection.execute('''INSERT INTO vectors VALUES(?,?,?,?,?) ON CONFLICT(namespace,input_sha256)
            DO UPDATE SET dimensions=excluded.dimensions,vector=excluded.vector,checksum=excluded.checksum''',
            (namespace, key, dimensions, raw, sha256(namespace.encode() + key.encode() + raw).hexdigest()))
