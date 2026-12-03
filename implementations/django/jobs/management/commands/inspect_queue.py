import json
import os
from datetime import datetime

from django.core.management.base import BaseCommand
from django.db.models import Count
from django.utils.timezone import now
from redis import Redis

from benchmark.celery import QUEUES
from jobs.models import JobAttempt


class Command(BaseCommand):
    help = "Report Redis deliveries and durable PostgreSQL failures per queue."

    def handle(self, *args, **options):
        with Redis.from_url(os.environ["WB_REDIS_URL"]) as redis, redis.pipeline() as pipe:
            for queue in QUEUES:
                pipe.llen(queue)
            pipe.hvals("unacked")
            *ready, unacknowledged = pipe.execute()

        failures = dict(JobAttempt.objects.filter(failed_at__isnull=False).values("queue").annotate(
            count=Count("id"),
        ).values_list("queue", "count"))
        counts = {
            queue: {"queued": count, "running": 0, "scheduled_retries": 0, "terminal_failures": failures.get(queue, 0)}
            for queue, count in zip(QUEUES, ready, strict=True)
        }
        observed_at = now()
        for delivery in unacknowledged:
            message, _, queue = json.loads(delivery)
            if queue in counts:
                eta = message["headers"].get("eta")
                metric = "scheduled_retries" if eta and datetime.fromisoformat(eta) > observed_at else "running"
                counts[queue][metric] += 1
        self.stdout.write(json.dumps(counts))
