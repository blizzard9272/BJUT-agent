from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool
config=context.config
engine=create_engine(config.attributes['database_url'],poolclass=NullPool)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():context.run_migrations()
