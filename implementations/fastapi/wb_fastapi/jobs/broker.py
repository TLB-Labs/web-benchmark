from logging.config import dictConfig
from os import environ, getpid
from pathlib import Path

from celery import Celery
from celery.signals import setup_logging, worker_process_init, worker_ready
from kombu import Queue
from kombu.exceptions import OperationalError
from redis import Redis

from ..observability import LOGGING
from ..problems import Problem
from ..storage import object_store


NOTIFICATIONS = "notifications"
FILE_DELETIONS = "file-deletions"
REPORTS = "reports"
QUEUES = (NOTIFICATIONS, FILE_DELETIONS, REPORTS)
VISIBILITY_SECONDS = 135
ATTEMPT_SECONDS = 120

app = Celery("wb_fastapi", include=["wb_fastapi.jobs.tasks"])
app.conf.update(
    broker_url=environ.get("WB_REDIS_URL"),
    broker_transport_options={
        "visibility_timeout": VISIBILITY_SECONDS,
        "unacked_restore_interval": 1,
        "unacked_restore_throttle": 1,
        "priority_steps": [0],
        "socket_connect_timeout": 2,
        "socket_timeout": 5,
    },
    visibility_timeout=VISIBILITY_SECONDS,
    task_ignore_result=True,
    task_queues=[Queue(name, routing_key=name) for name in QUEUES],
    task_create_missing_queues=False,
    task_default_queue=NOTIFICATIONS,
    task_serializer="json",
    accept_content=["json"],
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_acks_on_timeout=False,
    worker_cancel_long_running_tasks_on_connection_loss=True,
    worker_prefetch_multiplier=1,
    worker_soft_shutdown_timeout=30,
    task_soft_time_limit=ATTEMPT_SECONDS,
    task_time_limit=125,
)


def redis_client():
    return Redis.from_url(environ["WB_REDIS_URL"], socket_connect_timeout=2, socket_timeout=2)


def enqueue(queue, *args):
    try:
        app.send_task(f"wb_fastapi.{queue}", args=args, queue=queue)
    except OperationalError:
        raise Problem("service_unavailable") from None


@setup_logging.connect
def configure_logging(**kwargs):
    dictConfig(LOGGING)


@worker_process_init.connect
def initialise_storage(**kwargs):
    object_store(125)


@worker_ready.connect
def signal_readiness(**kwargs):
    if path := environ.get("WB_WORKER_READY_FILE"):
        ready = Path(path)
        temporary = ready.with_name(f".{ready.name}-{getpid()}")
        try:
            temporary.write_text("ready\n", encoding="ascii")
            temporary.replace(ready)
        finally:
            temporary.unlink(missing_ok=True)
