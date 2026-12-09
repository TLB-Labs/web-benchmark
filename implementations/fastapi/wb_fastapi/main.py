from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request
from sqlalchemy.exc import InterfaceError, OperationalError, TimeoutError

from .db import engine
from .directory.routes import router as directory_router
from .health import router as health_router
from .jobs.routes import router as jobs_router
from .observability import RequestContext
from .problems import Problem, handle_problem, problem_response
from .storage import object_store
from .wire import PathSegments
from .work.contributions import router as contributions_router
from .work.read_models import router as read_models_router
from .work.routes import router as work_router


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Initialize the process's pool before concurrent requests can reach the cache.
    database = engine()
    try:
        object_store(10)
        object_store(1, 1)
        yield
    finally:
        database.dispose()


api = FastAPI(
    docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False, lifespan=lifespan,
)
api.add_exception_handler(Problem, handle_problem)


def database_error(request: Request, exc: Exception):
    logger.warning("Database unavailable", extra={"error_type": type(exc).__name__})
    return problem_response(Problem("service_unavailable"))


for error in (InterfaceError, OperationalError, TimeoutError):
    api.add_exception_handler(error, database_error)


@api.exception_handler(Exception)
def internal_error(request: Request, exc: Exception):
    logger.error("Unexpected request failure", extra={"error_type": type(exc).__name__})
    return problem_response(Problem("internal_error"))


api.include_router(health_router)
api.include_router(directory_router)
api.include_router(work_router)
api.include_router(contributions_router)
api.include_router(read_models_router)
api.include_router(jobs_router)
app = RequestContext(PathSegments(api))
