import json
from datetime import datetime

from sqlalchemy import func
from sqlmodel import Session, select

from ..clock import utc_now
from ..db import bookkeeping_engine
from .broker import QUEUES, redis_client
from .models import JobAttempt


def main():
    with redis_client() as redis, redis.pipeline() as pipe:
        for queue in QUEUES:
            pipe.llen(queue)
        pipe.hvals("unacked")
        *queued, unacknowledged = pipe.execute()

    with Session(bookkeeping_engine()) as db:
        failed = dict(db.exec(
            select(JobAttempt.queue, func.count()).where(JobAttempt.failed_at.is_not(None)).group_by(JobAttempt.queue)
        ).all())
    counts = {
        queue: {
            "queued": count, "running": 0, "scheduled_retries": 0,
            "terminal_failures": failed.get(queue, 0),
        }
        for queue, count in zip(QUEUES, queued, strict=True)
    }
    now = utc_now()
    for delivery in unacknowledged:
        message, _, queue = json.loads(delivery)
        eta = message["headers"].get("eta")
        if queue in counts:
            metric = "scheduled_retries" if eta and datetime.fromisoformat(eta) > now else "running"
            counts[queue][metric] += 1
    print(json.dumps(counts))


if __name__ == "__main__":
    main()
