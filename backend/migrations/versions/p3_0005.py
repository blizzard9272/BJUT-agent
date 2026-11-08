"""Bind budget reservations to the approval batch that funded them."""
from alembic import op
revision='p3_0005'
down_revision='p3_0004'
branch_labels=None
depends_on=None

def upgrade():
    op.execute('ALTER TABLE rag_requests ADD COLUMN web_batch TEXT')
    op.execute('ALTER TABLE rag_requests ADD COLUMN model_batch TEXT')
    op.execute('CREATE INDEX rag_requests_web_batch ON rag_requests(web_batch)')
    op.execute('CREATE INDEX rag_requests_model_batch ON rag_requests(model_batch)')

def downgrade():
    raise RuntimeError('Restore into a new target; local history must not be erased')
