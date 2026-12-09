import os
from pathlib import Path

from celery import Celery
from celery.signals import setup_logging, worker_process_init, worker_ready
from kombu import Queue


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "benchmark.settings")
QUEUES = ("notifications", "file-deletions", "reports")
VISIBILITY_SECONDS = 135
ATTEMPT_SECONDS = 120

app = Celery("benchmark", include=["jobs.tasks"])
app.conf.update(
    broker_url=os.environ.get("WB_REDIS_URL"),
    broker_transport_options={
        "visibility_timeout": VISIBILITY_SECONDS,
        # A worker killed during a restore scan can leave this mutex behind.
        # Its expiry must not delay redelivery past the recovery deadline.
        "unacked_mutex_expire": 30,
        "unacked_restore_interval": 1,
        "unacked_restore_throttle": 1,
        "priority_steps": [0],
    },
    result_backend=os.environ.get("WB_REDIS_URL"),
    result_backend_transport_options={"visibility_timeout": VISIBILITY_SECONDS},
    visibility_timeout=VISIBILITY_SECONDS,
    task_ignore_result=True,
    task_queues=[Queue(name, routing_key=name) for name in QUEUES],
    task_create_missing_queues=False,
    task_default_queue="notifications",
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_acks_on_timeout=False,
    worker_cancel_long_running_tasks_on_connection_loss=True,
    worker_prefetch_multiplier=1,
    worker_soft_shutdown_timeout=30,
    # The application enforces the attempt deadline. A soft-limit signal at
    # that deadline can interrupt transaction cleanup or retry publication.
    task_time_limit=125,
)


@setup_logging.connect
def keep_django_logging(**kwargs):
    # Django installs the operational JSON handlers during Celery's Django setup.
    pass


@worker_ready.connect
def signal_readiness(**kwargs):
    if path := os.environ.get("WB_WORKER_READY_FILE"):
        ready = Path(path)
        marker = ready.with_name(f".{ready.name}-{os.getpid()}")
        marker.touch()
        marker.replace(ready)


@worker_process_init.connect
def initialise_storage(**kwargs):
    from .storage import object_store

    object_store(125)
