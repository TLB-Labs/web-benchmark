from django.db import models
from django.db.models.functions import Now


class Record(models.Model):
    created_at = models.DateTimeField(db_default=Now())
    updated_at = models.DateTimeField(db_default=Now())

    class Meta:
        abstract = True
        managed = False


class VersionedRecord(Record):
    version = models.PositiveIntegerField(db_default=1)

    class Meta(Record.Meta):
        abstract = True
