"""Additive cloud consent and receipts; separate version table preserves legacy reads."""
from alembic import op
revision='cloud_0001'
down_revision=None
branch_labels=None
depends_on=None

def upgrade():
    op.execute('ALTER TABLE p3_space DROP CONSTRAINT IF EXISTS p3_space_data_domain_check')
    op.execute("ALTER TABLE p3_space ADD CONSTRAINT p3_space_data_domain_check CHECK(data_domain IN ('public','internal_simulated','internal_personal'))")
    op.execute('''CREATE TABLE IF NOT EXISTS p34_cloud_target(singleton INTEGER PRIMARY KEY CHECK(singleton=1),nonce TEXT NOT NULL)''')
    op.execute('''CREATE TABLE IF NOT EXISTS p34_cloud_requests(request_id TEXT PRIMARY KEY REFERENCES p2_requests(request_id))''')
    op.execute('''CREATE TABLE IF NOT EXISTS cloud_batch_authorizations(batch_id TEXT PRIMARY KEY,policy_hash TEXT NOT NULL,
        approved BOOLEAN NOT NULL DEFAULT false,authorization_epoch BIGINT NOT NULL DEFAULT 0)''')
    op.execute('ALTER TABLE cloud_batch_authorizations ALTER COLUMN approved SET DEFAULT false')
    op.execute('ALTER TABLE cloud_batch_authorizations ADD COLUMN IF NOT EXISTS authorization_epoch BIGINT NOT NULL DEFAULT 0')
    op.execute('''CREATE TABLE IF NOT EXISTS cloud_request_grants(request_id TEXT PRIMARY KEY REFERENCES p2_requests(request_id),
        policy_hash TEXT NOT NULL,authorization_epoch BIGINT NOT NULL DEFAULT -1)''')
    op.execute('ALTER TABLE cloud_request_grants ADD COLUMN IF NOT EXISTS authorization_epoch BIGINT NOT NULL DEFAULT -1')
    op.execute('''CREATE TABLE IF NOT EXISTS cloud_embedding_attempts(payload_hash TEXT PRIMARY KEY,
        ledger_id TEXT NOT NULL REFERENCES rag_requests(request_id))''')
    op.execute('''CREATE TABLE cloud_deployment_registration(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        target_path TEXT NOT NULL,space_id TEXT NOT NULL,nonce TEXT NOT NULL,policy_path TEXT NOT NULL)''')
    op.execute('''CREATE TABLE cloud_operator_audit(id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        action TEXT NOT NULL,actor TEXT NOT NULL,approval_ref TEXT NOT NULL,batch_id TEXT,policy_hash TEXT,
        authorization_epoch BIGINT,details_json TEXT NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT now())''')
    op.execute('''CREATE OR REPLACE FUNCTION cloud_authorization_epoch_change() RETURNS trigger AS $$
        BEGIN IF OLD.approved IS DISTINCT FROM NEW.approved OR OLD.policy_hash IS DISTINCT FROM NEW.policy_hash
        THEN NEW.authorization_epoch := OLD.authorization_epoch + 1; ELSE NEW.authorization_epoch := OLD.authorization_epoch; END IF;
        RETURN NEW; END; $$ LANGUAGE plpgsql''')
    op.execute('DROP TRIGGER IF EXISTS cloud_authorization_epoch_trigger ON cloud_batch_authorizations')
    op.execute('''CREATE TRIGGER cloud_authorization_epoch_trigger BEFORE UPDATE ON cloud_batch_authorizations
        FOR EACH ROW EXECUTE FUNCTION cloud_authorization_epoch_change()''')
    op.execute('''CREATE OR REPLACE FUNCTION cloud_audit_append_only() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'cloud_audit_append_only'; END; $$ LANGUAGE plpgsql''')
    op.execute('CREATE TRIGGER cloud_audit_immutable BEFORE UPDATE OR DELETE ON cloud_operator_audit FOR EACH ROW EXECUTE FUNCTION cloud_audit_append_only()')

def downgrade():
    raise RuntimeError('Cloud history and unknown receipts must be retained; switch the runtime slot instead')
