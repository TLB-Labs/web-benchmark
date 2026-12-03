"""Canonical work records accessed by the membership suspension guard."""

from django.db import models

from directory.models import Membership, OrganisationRecord


class WorkOrderCounter(OrganisationRecord):
    organisation = models.OneToOneField("directory.Organisation", on_delete=models.DO_NOTHING)
    last_number = models.BigIntegerField(db_default=0)

    class Meta(OrganisationRecord.Meta):
        db_table = "work_order_counters"


class WorkOrder(OrganisationRecord):
    owner_membership = models.ForeignKey(Membership, on_delete=models.DO_NOTHING, db_constraint=False)
    state = models.TextField()

    class Meta(OrganisationRecord.Meta):
        db_table = "work_orders"


class Task(OrganisationRecord):
    assignee_membership = models.ForeignKey(Membership, on_delete=models.DO_NOTHING, db_constraint=False, null=True)
    state = models.TextField()

    class Meta(OrganisationRecord.Meta):
        db_table = "tasks"
