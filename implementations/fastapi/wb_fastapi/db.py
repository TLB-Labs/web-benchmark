from collections.abc import Iterator
from functools import lru_cache
from os import environ
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool
from sqlmodel import Session, create_engine


def database_url():
    return make_url(environ["WB_DATABASE_URL"]).set(drivername="postgresql+psycopg")


@lru_cache
def engine():
    return create_engine(
        database_url(),
        connect_args={"connect_timeout": 2},
        hide_parameters=True,
        pool_pre_ping=True,
        pool_size=int(environ["DB_POOL_SIZE"]),
        max_overflow=0,
        pool_timeout=3,
    )


def bookkeeping_engine():
    return create_engine(database_url(), hide_parameters=True, poolclass=NullPool)


def get_session(request: Request) -> Iterator[Session]:
    bind = engine()
    if request.method == "GET":
        bind = bind.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
    with Session(bind, expire_on_commit=False) as session:
        yield session


Database = Annotated[Session, Depends(get_session, scope="function")]
