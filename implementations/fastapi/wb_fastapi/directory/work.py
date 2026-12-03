from sqlalchemy import BigInteger, Text
from sqlmodel import Field

from ..models import VersionedOrganisationRecord, identity, organisation_key, organisation_pair


class WorkOrder(VersionedOrganisationRecord, table=True):
    __tablename__ = "work_orders"
    __table_args__ = (organisation_pair(), organisation_key("owner_membership_id", "memberships"))

    id: int | None = identity()
    owner_membership_id: int = Field(sa_type=BigInteger)
    state: str = Field(sa_type=Text)


class Task(VersionedOrganisationRecord, table=True):
    __tablename__ = "tasks"
    __table_args__ = (organisation_pair(), organisation_key("assignee_membership_id", "memberships"))

    id: int | None = identity()
    assignee_membership_id: int | None = Field(default=None, sa_type=BigInteger)
    state: str = Field(sa_type=Text)
