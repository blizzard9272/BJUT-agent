"""Persistent web quota: group firecrawl requests by Asia/Shanghai calendar day."""
from alembic import op
revision='p3_0006'
down_revision='p3_0005'
branch_labels=None
depends_on=None

def upgrade():
    op.execute('ALTER TABLE rag_requests ADD COLUMN usage_day TEXT')
    op.execute('CREATE INDEX rag_requests_usage_day ON rag_requests(usage_day)')

def downgrade():
    raise RuntimeError('Restore into a new target; local history must not be erased')
