"""PostgreSQL repository boundary for the existing short transaction services.

Only this module adapts the legacy qmark SQL dialect. PostgreSQL never falls back
to SQLite. Schema changes are exclusively Alembic migrations, not runtime DDL.
"""
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3

from sqlalchemy import create_engine,event
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool,QueuePool
from sqlalchemy.exc import SQLAlchemyError
import psycopg
from psycopg.pq import TransactionStatus

REVISION = 'p2_0002'
WRITE_LOCK = 6806192026


def is_postgres(path):
    return Path(path).suffix == '.json' and Path(path).name.endswith('.pg.json')


def configuration(path):
    value = json.loads(Path(path).read_text('utf-8'))
    if value.get('backend') != 'postgresql':
        raise ValueError('Invalid PostgreSQL target descriptor')
    # Credentials are in a separate ignored local file, never runtime reports.
    credentials = Path(value['credentials_file'])
    value['url'] = credentials.read_text('utf-8').strip()
    return value


@lru_cache(maxsize=16)
def engine_for(path):
    cfg = configuration(path)
    # Database locality is independent of whether answer generation uses a cloud
    # model. Reuse loopback connections in either mode; retain NullPool remotely.
    local=cfg.get('local_model_only') is True or make_url(cfg['url']).host in {'127.0.0.1','::1','localhost'}
    engine=create_engine(cfg['url'], poolclass=QueuePool if local else NullPool,
                         **({'pool_size':3,'max_overflow':2,'pool_timeout':5} if local else {}),
                         connect_args={'connect_timeout': 5, 'application_name': 'bjut-p1'})
    if local:
        @event.listens_for(engine,'checkout')
        def reset_driver(connection,record,proxy):
            # Legacy short-transaction services borrow raw connections and set
            # autocommit. Restore the driver before SQLAlchemy's next borrower.
            if connection.info.transaction_status!=TransactionStatus.IDLE:connection.rollback()
            connection.autocommit=False
    return engine


class Row:
    def __init__(self, names, values):
        self.names, self.values = names, tuple(values)
    def keys(self): return self.names
    def __getitem__(self, key):
        return self.values[key if isinstance(key, int) else self.names.index(key)]
    def __iter__(self): return iter(self.values)
    def __len__(self): return len(self.values)


class Result:
    def __init__(self, cursor=None, *, rows=None):
        self.lastrowid = None
        self.rowcount = cursor.rowcount if cursor else 0
        names = [col.name for col in cursor.description] if cursor and cursor.description else []
        self.rows = [Row(names, row) for row in cursor.fetchall()] if names else (rows or [])
        self.position = 0
    def fetchone(self):
        if self.position >= len(self.rows): return None
        row = self.rows[self.position]; self.position += 1; return row
    def fetchall(self):
        rows = self.rows[self.position:]; self.position = len(self.rows); return rows
    def __iter__(self): return iter(self.fetchall())


class Connection:
    dialect = 'postgresql'
    def __init__(self, path, *, autocommit=False):
        from security.data_domains import assert_target
        assert_target(path)
        try:
            self.pool_connection = engine_for(str(Path(path).resolve())).raw_connection()
        except SQLAlchemyError as error:
            raise sqlite3.DatabaseError('PostgreSQL connection unavailable') from error
        self.raw = self.pool_connection.driver_connection
        self.raw.autocommit = True
        self.ledger_autocommit = autocommit
    @property
    def in_transaction(self):
        return self.raw.info.transaction_status != TransactionStatus.IDLE
    def __enter__(self): return self
    def __exit__(self, typ, value, traceback):
        self.rollback() if typ else self.commit()
    def close(self):
        self.rollback(); self.pool_connection.close()
    def commit(self):
        try:
            if self.in_transaction: self.raw.execute('COMMIT')
        except psycopg.Error as error:
            raise sqlite3.DatabaseError('PostgreSQL commit failed ['+(error.sqlstate or 'connection')+']') from error
    def rollback(self):
        if self.in_transaction: self.raw.execute('ROLLBACK')
    def _write_begin(self):
        if not self.in_transaction:
            self.raw.execute('BEGIN')
        self.raw.execute('SELECT pg_advisory_xact_lock(%s)', (WRITE_LOCK,))
    def execute(self, sql, params=()):
        statement = sql.strip()
        command = statement.split(None, 1)[0].upper()
        try:
            if statement.upper() == 'BEGIN IMMEDIATE':
                self._write_begin(); return Result()
            if statement.upper() == 'BEGIN':
                if not self.in_transaction:
                    self.raw.execute('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY')
                return Result()
            if command in {'COMMIT', 'ROLLBACK'}:
                self.commit() if command == 'COMMIT' else self.rollback(); return Result()
            if 'sqlite_master' in statement:
                statement = statement.replace('sqlite_master', 'information_schema.tables')
                statement = re.sub(r"type\s*=\s*'table'", "table_schema='public'", statement)
                statement = re.sub(r'\bname\b', 'table_name', statement)
                if re.match(r'SELECT\s+table_name\s+FROM', statement, re.I):
                    statement = statement.replace('SELECT table_name FROM', 'SELECT table_name AS name FROM')
            statement = re.sub(r'\browid\b', '_row_order', statement)
            # No runtime schema creation; a missing or stale migration is fatal.
            if command in {'CREATE', 'ALTER', 'PRAGMA'}:
                raise RuntimeError('Use Alembic for PostgreSQL schema changes')
            # Escape literal SQL percent before adding psycopg placeholders.
            statement = statement.replace('%', '%%').replace('?', '%s')
            write = command in {'INSERT', 'UPDATE', 'DELETE'}
            if write and not self.in_transaction and not self.ledger_autocommit:
                self._write_begin()
            returning = bool(re.match(r'INSERT\s+INTO\s+(documents|faqs)\b', statement, re.I)) and 'RETURNING' not in statement.upper()
            if returning: statement += ' RETURNING id'
            with self.raw.cursor() as cursor:
                cursor.execute(statement, tuple(params))
                result = Result(cursor)
            if returning: result.lastrowid = result.rows[0][0] if result.rows else None
            return result
        except psycopg.Error as error:
            # Existing service recovery paths catch sqlite3.Error; do not expose
            # connection details, credentials or provider data in HTTP errors.
            raise sqlite3.DatabaseError('PostgreSQL operation failed [' + (error.sqlstate or 'connection') + ']') from error
    def executemany(self, sql, values):
        for row in values: self.execute(sql, row)
    def executescript(self, sql):
        raise RuntimeError('Use Alembic for PostgreSQL schema changes')


def assert_schema(path):
    with engine_for(str(Path(path).resolve())).connect() as c:
        if c.exec_driver_sql('SELECT version_num FROM alembic_version').scalar_one() not in {'p1_0001', REVISION, 'p3_0003', 'p3_0004', 'p3_0005', 'p3_0006'}:
            raise RuntimeError('PostgreSQL schema version mismatch; run migration')


def runtime_database(path):
    with engine_for(str(Path(path).resolve())).connect() as c:
        row = c.exec_driver_sql("SELECT current_database(), current_user, inet_server_addr()::text, inet_server_port(), current_setting('server_version'), (SELECT extversion FROM pg_extension WHERE extname='vector'), (SELECT version_num FROM alembic_version), pg_postmaster_start_time()::text").one()
    return dict(zip(['database', 'role', 'host', 'port', 'server_version', 'pgvector_version', 'schema_revision', 'database_started_at'], row)) | {'backend': 'postgresql', 'semantic_executor': 'pgvector-exact-cosine'}
