from dataclasses import replace
from pathlib import Path

import pytest

from compliance.contribution_fixtures import create_comment, multipart, parent_query, upload_attachment, upload_parts
from compliance.directory_fixtures import add_member, found, member_path, roles
from compliance.http import Api, Contract
from compliance.isolation import ABSENT_ID, Invocation, check_isolation, isolation_cases
from compliance.postgres import FixtureControl
from compliance.work_fixtures import create_order, create_task, hierarchy

OPERATIONS = (
    "listComments", "createComment", "updateComment", "deleteComment",
    "listAttachments", "createAttachment", "downloadAttachment", "deleteAttachment",
    "listActivityRecords", "getDashboard",
)


def pytest_generate_tests(metafunc):
    if "contribution_isolation_case" in metafunc.fixturenames:
        contract = Contract(Path(__file__).resolve().parents[1])
        metafunc.parametrize("contribution_isolation_case", list(isolation_cases(contract, OPERATIONS)))


@pytest.fixture(scope="module")
def contributions(attempt, contract):
    api = Api(contract, {"http": []})
    control = FixtureControl(attempt.database)
    admin, foreign, technician, suspended, invited = (found(api, control) for _ in range(5))
    primary_roles = roles(api, admin)
    add_member(api, admin, foreign.email, primary_roles["Viewer"])
    member = add_member(api, admin, technician.email, primary_roles["Technician"])
    technician = replace(technician, membership_id=member["id"], path=admin.path)
    suspended_member = add_member(api, admin, suspended.email, primary_roles["Viewer"])
    api.operation("updateMembership", 200, token=admin.token, path=member_path(admin, suspended_member),
                  payload={"version": suspended_member["version"], "state": "suspended"})
    control.invitations(invited.email, [admin.path["organisationId"]])
    revoked = control.token(admin.user_id)
    api.operation("deleteSession", 204, token=revoked)

    def records(actor, *, assignee=None):
        _, project = hierarchy(api, actor)
        order = create_order(api, actor, project)
        task = create_task(api, actor, order, assigneeId=assignee)
        parent = {"type": "task", "id": task["id"]}
        return parent, create_comment(api, actor, parent), upload_attachment(api, actor, parent)

    visible, comment, attachment = records(admin, assignee=technician.membership_id)
    invisible, hidden_comment, hidden_attachment = records(admin)
    other, foreign_comment, foreign_attachment = records(foreign)
    foreign_ids = foreign.path | {"commentId": foreign_comment["id"], "attachmentId": foreign_attachment["id"]}

    actors = {
        "expired_bearer": control.token(admin.user_id, expired=True), "revoked_bearer": revoked,
        "missing_permission": foreign.token, "invited": invited.token, "suspended": suspended.token,
    }
    base = Invocation(admin.token, admin.path)
    comment_item = replace(base, path=base.path | {"commentId": comment["id"]})
    attachment_item = replace(base, path=base.path | {"attachmentId": attachment["id"]})

    def collection(operation, parent):
        if operation.startswith("list"):
            return replace(base, query=parent_query(parent))
        if operation == "createComment":
            return replace(base, payload={"parent": parent, "body": "Inspection notes"})
        return replace(base, **multipart(upload_parts(parent)))

    variants = {}
    invocations = {
        "updateComment": replace(comment_item, payload={"version": 1, "body": "Edited inspection notes"}),
        "deleteComment": replace(comment_item, query="version=1"),
        "downloadAttachment": attachment_item,
        "deleteAttachment": attachment_item,
        "listActivityRecords": base,
        "getDashboard": base,
    }
    for operation in ("listComments", "createComment", "listAttachments", "createAttachment"):
        invocations[operation] = collection(operation, visible)
        foreign_dimension = "foreign_parent" if operation.startswith("list") else "foreign_body_reference"
        variants[operation] = {
            "absent_parent": collection(operation, {"type": "task", "id": ABSENT_ID}),
            foreign_dimension: collection(operation, other),
            "invisible_record": replace(collection(operation, invisible), token=technician.token),
        }
    for operation, parameter, hidden in (
        ("updateComment", "commentId", hidden_comment), ("deleteComment", "commentId", hidden_comment),
        ("downloadAttachment", "attachmentId", hidden_attachment), ("deleteAttachment", "attachmentId", hidden_attachment),
    ):
        variants[operation] = {"invisible_record": replace(
            invocations[operation], token=technician.token, path=base.path | {parameter: hidden["id"]},
        )}

    return invocations, actors, foreign_ids, variants


def test_contribution_isolation(api, contributions, contribution_isolation_case):
    invocations, actors, foreign_ids, alternatives = contributions
    operation = contribution_isolation_case.operation
    check_isolation(api, contribution_isolation_case, invocations[operation], actors=actors,
                    foreign_ids=foreign_ids, alternatives=alternatives.get(operation, {}))
