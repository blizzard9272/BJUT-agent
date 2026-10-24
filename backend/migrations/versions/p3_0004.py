"""P3.2 approved loopback route and independent local inference ledger."""
from alembic import op
revision='p3_0004'
down_revision='p3_0003'
branch_labels=None
depends_on=None

def upgrade():
    op.execute('''CREATE TABLE p32_model_route (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        endpoint TEXT NOT NULL CHECK(endpoint='http://127.0.0.1:11435'),
        model TEXT NOT NULL CHECK(model='qwen3:4b-instruct-2507-q4_K_M'),
        digest TEXT NOT NULL CHECK(digest ~ '^[a-f0-9]{64}$'),
        context_tokens INTEGER NOT NULL CHECK(context_tokens=8192),
        max_output_tokens INTEGER NOT NULL CHECK(max_output_tokens=900),
        verified_tools BOOLEAN NOT NULL CHECK(verified_tools=true),
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    op.execute('''CREATE FUNCTION p32_route_revision() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN UPDATE p3_space SET revision=revision+1 WHERE singleton=1; RETURN NULL; END $$''')
    op.execute('CREATE TRIGGER p32_route_epoch AFTER INSERT OR UPDATE OR DELETE ON p32_model_route FOR EACH STATEMENT EXECUTE FUNCTION p32_route_revision()')
    op.execute('''CREATE TABLE p32_local_calls (
        id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES p2_requests(request_id),
        step_key TEXT NOT NULL, attempt INTEGER NOT NULL,
        model TEXT NOT NULL, digest TEXT NOT NULL, endpoint TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('started','settled','uncertain')),
        payload_sha256 TEXT NOT NULL, payload_bytes INTEGER NOT NULL,
        started_at DOUBLE PRECISION NOT NULL, ended_at DOUBLE PRECISION,
        input_tokens INTEGER, output_tokens INTEGER, elapsed_ms INTEGER,
        load_duration_ns BIGINT, eval_duration_ns BIGINT, error_code TEXT,
        UNIQUE(request_id,step_key,attempt))''')

def downgrade():
    raise RuntimeError('Restore into a new target; local history must not be erased')
