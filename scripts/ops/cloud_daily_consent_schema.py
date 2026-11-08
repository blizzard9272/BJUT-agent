"""Install experimental consent epoch only into an explicit synthetic trial target."""
import argparse, json, os
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]

def install(home):
    home=home.resolve()
    if not home.is_relative_to((ROOT/'var/trials').resolve()):raise ValueError('synthetic_target_required')
    policy=json.loads((home/'cloud-policy.local.json').read_text('utf-8'))
    target=Path(policy['target']).resolve()
    if not target.is_relative_to(home) or policy.get('version')!=2:raise ValueError('synthetic_target_mismatch')
    from persistence.postgres_store import engine_for
    with engine_for(str(target)).begin() as c:
        c.exec_driver_sql('ALTER TABLE cloud_batch_authorizations ADD COLUMN IF NOT EXISTS authorization_epoch BIGINT NOT NULL DEFAULT 0')
        c.exec_driver_sql('ALTER TABLE cloud_request_grants ADD COLUMN IF NOT EXISTS authorization_epoch BIGINT NOT NULL DEFAULT -1')
        c.exec_driver_sql('''CREATE OR REPLACE FUNCTION cloud_authorization_epoch_change() RETURNS trigger AS $$
            BEGIN IF OLD.approved IS DISTINCT FROM NEW.approved OR OLD.policy_hash IS DISTINCT FROM NEW.policy_hash
            THEN NEW.authorization_epoch := OLD.authorization_epoch + 1; ELSE NEW.authorization_epoch := OLD.authorization_epoch; END IF;
            RETURN NEW; END; $$ LANGUAGE plpgsql''')
        c.exec_driver_sql('DROP TRIGGER IF EXISTS cloud_authorization_epoch_trigger ON cloud_batch_authorizations')
        c.exec_driver_sql('''CREATE TRIGGER cloud_authorization_epoch_trigger BEFORE UPDATE ON cloud_batch_authorizations
            FOR EACH ROW EXECUTE FUNCTION cloud_authorization_epoch_change()''')
    print(json.dumps({'target':str(target),'epoch_guard_installed':True}))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--home',type=Path,required=True);install(p.parse_args().home)
