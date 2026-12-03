import os
from datetime import datetime

import django
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext

os.environ["DJANGO_SETTINGS_MODULE"] = "settings"
django.setup()

from records.models import Attachment, Comment, Task, WorkOrder

print("Django", django.get_version())
call_command("migrate", interactive=False)
call_command("makemigrations", check=True, dry_run=True)

organisation = 5000000001
member = 5100000001
order = WorkOrder.objects.get(organisation_id=organisation, pk=5300000001)
instant = datetime.fromisoformat("2026-12-03T12:34:56.123456+00:00")
task = order.tasks.create(organisation_id=organisation, title="Inspect", created_at=instant)
comment = task.comments.create(organisation_id=organisation, author_membership_id=member, body="Task note")
order.comments.create(organisation_id=organisation, author_membership_id=member, body="Work order note")
attachment = Attachment.objects.create(
    organisation_id=organisation, uploader_membership_id=member, task=task, object_key="task-file",
)
assert Task.objects.select_related("work_order").get(pk=task.pk).work_order.pk == order.pk
assert Comment.objects.select_related("task").get(pk=comment.pk).task.pk == task.pk
assert Attachment.objects.select_related("task").get(pk=attachment.pk).task.pk == task.pk
with CaptureQueriesContext(connection) as queries:
    loaded = WorkOrder.objects.prefetch_related("tasks__comments", "comments").get(pk=order.pk)
    assert [item.pk for item in loaded.tasks.all()] == [task.pk]
    assert [item.body for item in loaded.tasks.all()[0].comments.all()] == ["Task note"]
    assert [item.body for item in loaded.comments.all()] == ["Work order note"]
assert len(queries) == 4
print(f"PASS association writes and reads, eager load ({len(queries)} queries), task ID {task.pk}")
