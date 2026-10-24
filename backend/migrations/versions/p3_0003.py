"""P3.1 database-wide space binding, request epochs and local denial audit."""
from alembic import op
revision = 'p3_0003'
down_revision = 'p2_0002'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''CREATE TABLE p3_space (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        space_id TEXT NOT NULL UNIQUE, data_domain TEXT NOT NULL
            CHECK(data_domain IN ('public','internal_simulated')),
        external_allowed BOOLEAN NOT NULL DEFAULT false,
        revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>0),
        approved_model TEXT CHECK(approved_model IS NULL),
        CHECK(data_domain='public' OR external_allowed=false))''')
    op.execute('''CREATE TABLE p3_request_spaces (
        request_id TEXT PRIMARY KEY REFERENCES p2_requests(request_id),
        space_id TEXT NOT NULL REFERENCES p3_space(space_id),
        policy_revision INTEGER NOT NULL CHECK(policy_revision>0))''')
    op.execute('''CREATE TABLE p3_egress_denials (
        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        kind TEXT NOT NULL, code TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    op.execute('''CREATE FUNCTION p3_protect_space() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.space_id<>OLD.space_id OR NEW.data_domain<>OLD.data_domain THEN
                RAISE EXCEPTION 'Space identity is immutable';
            END IF;
            NEW.revision:=OLD.revision+1;
            RETURN NEW;
        END $$''')
    op.execute('CREATE TRIGGER p3_policy_revision BEFORE UPDATE ON p3_space FOR EACH ROW EXECUTE FUNCTION p3_protect_space()')


def downgrade():
    raise RuntimeError('Restore into a new target; do not delete space state')
