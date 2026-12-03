from alembic import context

from wb_fastapi.db import bookkeeping_engine


engine = bookkeeping_engine()
with engine.connect() as connection:
    context.configure(connection=connection, version_table_schema="public")
    with context.begin_transaction():
        context.run_migrations()
