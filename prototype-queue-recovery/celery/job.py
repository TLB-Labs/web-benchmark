import os
import sys
import time

import psycopg
from celery import Celery

app = Celery("probe", broker="redis://redis/0", backend="redis://redis/1")
visibility = int(os.getenv("VISIBILITY", "135"))
app.conf.update(
    broker_transport_options={
        "visibility_timeout": visibility,
        "unacked_restore_interval": 1,
        "unacked_restore_throttle": 1,
    },
    result_backend_transport_options={"visibility_timeout": visibility},
    visibility_timeout=visibility,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_cancel_long_running_tasks_on_connection_loss=True,
    worker_prefetch_multiplier=1,
    task_time_limit=125,
    worker_soft_shutdown_timeout=30,
)


@app.task(name="probe.run", bind=True, max_retries=2)
def probe(self, key, seconds, fail):
    worker = os.getenv("HOSTNAME")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as db:
        attempt, = db.execute("select probe_start(%s,%s)", (key, worker)).fetchone()
        time.sleep(seconds if attempt == 1 else 0)
        if fail:
            db.execute("select probe_event(%s,%s,'error')", (key, worker))
            raise self.retry(exc=RuntimeError("synthetic failure"), countdown=2)
        db.execute("select probe_event(%s,%s,'finish')", (key, worker))


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["setup"]:
            pass
        case ["enqueue", key, seconds, fail]:
            probe.apply_async((key, int(seconds), fail == "1"), task_id=key)
        case ["status", key]:
            print(app.AsyncResult(key).state)
        case ["work"]:
            os.execvp("celery", [
                "celery", "-A", "job", "worker", "--concurrency=1", "--loglevel=INFO",
            ])
