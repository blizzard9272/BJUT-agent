"""Versioned finite conversation requests and external-step receipts (P2)."""
from alembic import op
revision='p2_0002'
down_revision='p1_0001'
branch_labels=None
depends_on=None

def upgrade():
    op.execute('''CREATE TABLE p2_threads (
        thread_id TEXT PRIMARY KEY, state_version INTEGER NOT NULL DEFAULT 1,
        history_json TEXT NOT NULL DEFAULT '[]', created_at DOUBLE PRECISION NOT NULL)''')
    op.execute('''CREATE TABLE p2_requests (
        request_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL REFERENCES p2_threads,
        state_version INTEGER NOT NULL DEFAULT 1, query TEXT NOT NULL,
        input_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'ready',
        result_json TEXT, created_at DOUBLE PRECISION NOT NULL, deadline DOUBLE PRECISION,
        error_code TEXT)''')
    op.execute('CREATE INDEX p2_requests_thread ON p2_requests(thread_id, created_at)')
    op.execute('''CREATE TABLE p2_steps (
        request_id TEXT NOT NULL REFERENCES p2_requests, step_key TEXT NOT NULL,
        input_hash TEXT NOT NULL, status TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 1,
        result_json TEXT, error_code TEXT, started_at DOUBLE PRECISION NOT NULL,
        ended_at DOUBLE PRECISION, PRIMARY KEY(request_id,step_key))''')
    op.execute('''CREATE TABLE p2_attempts (
        ledger_id TEXT PRIMARY KEY REFERENCES rag_requests(request_id),
        request_id TEXT NOT NULL, step_key TEXT NOT NULL, attempt INTEGER NOT NULL,
        FOREIGN KEY(request_id,step_key) REFERENCES p2_steps)''')
    op.execute('''CREATE TABLE p2_events (
        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        request_id TEXT NOT NULL REFERENCES p2_requests, node TEXT NOT NULL,
        status TEXT NOT NULL, elapsed_ms INTEGER NOT NULL, detail_json TEXT NOT NULL,
        created_at DOUBLE PRECISION NOT NULL)''')

def downgrade():
    raise RuntimeError('P2 state downgrade is not destructive; restore into a new target instead')
