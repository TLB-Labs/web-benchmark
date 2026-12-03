import os

from alembic import context
from sqlalchemy import create_engine
from sqlmodel import SQLModel

import models

with create_engine(os.environ["DATABASE_URL"].replace("postgresql:", "postgresql+psycopg:", 1)).connect() as connection:
    context.configure(connection=connection, target_metadata=SQLModel.metadata, compare_server_default=True)
    with context.begin_transaction():
        context.run_migrations()
