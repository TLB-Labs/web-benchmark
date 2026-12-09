from dataclasses import replace

from compliance.contribution_fixtures import create_comment, parent_query
from compliance.directory_fixtures import add_member, create_role, found, member_path, roles
from compliance.http import require
from compliance.test_tracer import case, problem
from compliance.work_fixtures import create_order, create_task, hierarchy, read_order, reject, transition


@case("comments.commands-and-pages", ("listComments", "positive"), ("createComment", "positive"),
      ("updateComment", "positive"), ("deleteComment", "positive"), ("updateComment", "validation"),
      ("deleteComment", "validation"))
def test_comment_creation_edit_and_deletion(api, control, observer, evidence):
    admin, person = found(api, control), found(api, control)
    member = add_member(api, admin, person.email, roles(api, admin)["Technician"])
    technician = replace(person, path=admin.path, membership_id=member["id"])
    _, project = hierarchy(api, admin)
    order = create_order(api, admin, project)
    task = create_task(api, admin, order, assigneeId=technician.membership_id)
    task_parent = {"type": "task", "id": task["id"]}
    order_parent = {"type": "work_order", "id": order["id"]}
    comment = create_comment(api, technician, task_parent, "Original\r\nnote\r\tend")
    require(comment["body"] == "Original\nnote\n\tend", "Comment bodies normalise both CRLF and bare CR")
    other = create_comment(api, technician, task_parent, "Another note")
    direct = create_comment(api, admin, order_parent)

    for parent, items in [(task_parent, [other, comment]), (order_parent, [direct])]:
        page, _ = api.operation("listComments", 200, token=technician.token, path=technician.path, query=parent_query(parent))
        require(page == {"items": items, "total": len(items), "offset": 0, "limit": 25},
                "Only comments on the selected visible parent are counted and returned")
    past_end, _ = api.operation("listComments", 200, token=technician.token, path=technician.path,
                                query=parent_query(task_parent, offset=2, limit=1))
    require(past_end == {"items": [], "total": 2, "offset": 2, "limit": 1}, "Comment totals survive a past-end page")

    target = technician.path | {"commentId": comment["id"]}
    same, _ = api.operation("updateComment", 200, token=technician.token, path=target,
                            payload={"version": 1, "body": "Original\r\nnote\r\tend"})
    require(same == comment, "An edit identical after normalisation preserves the whole representation")
    edited, _ = api.operation("updateComment", 200, token=technician.token, path=target,
                              payload={"version": 1, "body": "Edited"})
    require(edited == comment | {"version": 2, "body": "Edited", "updatedAt": edited["updatedAt"]},
            "An author edit changes only the comment body, time and version")
    reject(api, "updateComment", technician, target, "stale_version", payload={"version": 1, "body": "Stale"})
    reject(api, "deleteComment", technician, target, "invalid_parameters", status=400)
    reject(api, "deleteComment", technician, target, "stale_version", query="version=1")
    reject(api, "updateComment", admin, target, "forbidden", status=403, raw=b"invalid", media="text/plain")
    restricted = create_role(api, admin, "Assigned without contribute", ["be_assigned_tasks"])
    api.operation("updateMembership", 200, token=admin.token, path=member_path(admin, member),
                  payload={"version": member["version"], "roleId": restricted["id"]})
    reject(api, "updateComment", technician, target, "forbidden", status=403, payload={"version": 2, "body": "No grant"})
    api.operation("deleteComment", 204, token=technician.token, path=target, query="version=2")
    api.operation("deleteComment", 204, token=admin.token, path=admin.path | {"commentId": other["id"]}, query="version=1")
    require(read_order(api, admin, order)["version"] == 2, "Comment commands do not advance the work order version")
    changes = observer.rows("""
        SELECT actor_membership_id::text AS actor, action, before_values, after_values,
               parent_type, parent_id::text, work_order_id::text
        FROM activity_records
        WHERE organisation_id = :'org' AND record_type = 'comment' AND record_id = :'id' ORDER BY id
    """, org=admin.path["organisationId"], id=comment["id"])
    values = {"parent": task_parent, "authorId": technician.membership_id}
    require(changes == [
        {"actor": technician.membership_id, "action": action, "before_values": before, "after_values": after,
         "parent_type": "task", "parent_id": task["id"], "work_order_id": order["id"]}
        for action, before, after in [("created", None, values), ("updated", {}, {}), ("deleted", values, None)]
    ], "Comment activity retains ancestry and withholds text even for an edit")
    evidence["witnesses"].update(commentActivityRecords=3, noOpPreserved=True, commentTextWithheld=True)


@case("comments.validation-and-lifecycle", ("listComments", "validation"), ("createComment", "validation"),
      ("updateComment", "validation"), ("deleteComment", "validation"))
def test_comment_wire_and_lifecycle(api, control):
    actor = found(api, control)
    _, project = hierarchy(api, actor)
    order = create_order(api, actor, project)
    task = create_task(api, actor, order, assigneeId=actor.membership_id)
    parent = {"type": "work_order", "id": order["id"]}
    comment = create_comment(api, actor, parent, "𐍈" * 4000)
    target = actor.path | {"commentId": comment["id"]}
    for query in ("", "parentId=1", "parentType=task&parentId=01", parent_query(parent, limit=101),
                  parent_query(parent, offset=2147483648), parent_query(parent) + "&parentType=work_order"):
        reject(api, "listComments", actor, actor.path, "invalid_parameters", status=400, query=query)
    reject(api, "listComments", actor, actor.path, "not_found", status=404,
           query="parentType=work_order&parentId=9223372036854775807&unrelated=%zz")
    for body in ("", " \t\n", "x" * 4001, "control\0value", None, 42):
        reject(api, "createComment", actor, actor.path, "validation_failed", status=422,
               payload={"parent": parent, "body": body})
    for invalid in ({"type": "project", "id": project["id"]}, {"type": "task"}, {"type": "task", "id": "01"},
                    parent | {"unrecognised": True}, None):
        reject(api, "createComment", actor, actor.path, "validation_failed", status=422,
               payload={"parent": invalid, "body": "Valid text"})
    for payload in ({"version": 1}, {"body": "No version"}, {"version": "1", "body": "String version"},
                    {"version": 1, "body": "Try moving", "parent": parent}):
        reject(api, "updateComment", actor, target, "validation_failed", status=422, payload=payload)
    edited, reply = api.operation("updateComment", (400, 200), token=actor.token, path=target,
                                  raw=b'{"version":1,"body":"a","body":"b"}')
    if reply.status == 400:
        problem(edited, "malformed_request")
    else:
        require(edited == comment | {"version": 2, "body": "b", "updatedAt": edited["updatedAt"]},
                "A duplicate comment body uses the last value")
        comment = edited

    order = transition(api, actor, read_order(api, actor, order), "approve")
    task = transition(api, actor, task, "start", task=True)
    transition(api, actor, task, "finish", task=True, actualMinutes=30)
    order = transition(api, actor, read_order(api, actor, order), "complete")
    create_comment(api, actor, parent, "Available for sign-off")
    transition(api, actor, order, "sign_off")
    version = comment["version"]
    reject(api, "updateComment", actor, target, "stale_version", payload={"version": version + 1, "body": "Wrong version"})
    reject(api, "updateComment", actor, target, "lifecycle_conflict", payload={"version": version, "body": "Too late"})
    reject(api, "deleteComment", actor, target, "lifecycle_conflict", query=f"version={version}")
    api.operation("updateProject", 200, token=actor.token, path=actor.path | {"projectId": project["id"]},
                  payload={"version": project["version"], "state": "archived"})
    reject(api, "createComment", actor, actor.path, "lifecycle_conflict", payload={"parent": parent, "body": "Archived"})
    api.operation("listComments", 200, token=actor.token, path=actor.path, query=parent_query(parent))
