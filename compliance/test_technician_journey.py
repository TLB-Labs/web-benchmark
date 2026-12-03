from compliance.contribution_fixtures import create_comment, parent_query, upload_attachment
from compliance.directory_fixtures import Founder, add_member, found, roles
from compliance.http import require
from compliance.test_tracer import case, sign_in
from compliance.work_fixtures import create_order, create_task, hierarchy, read_order, read_task, transition


@case("journey.technicians-day", ("createSession", "positive"), ("listMyMemberships", "positive"),
      ("listWorkOrders", "positive"), ("getTask", "positive"), ("transitionTask", "positive"),
      ("createComment", "positive"), ("createAttachment", "positive"), ("downloadAttachment", "positive"))
def test_technicians_day(api, control, organisations, evidence):
    dispatcher = found(api, control)
    login = organisations[0]["roleLogins"]["Technician"]
    member = add_member(api, dispatcher, login["email"], roles(api, dispatcher)["Technician"])
    _, project = hierarchy(api, dispatcher)
    order = create_order(api, dispatcher, project)
    task = create_task(api, dispatcher, order, assigneeId=member["id"])
    transition(api, dispatcher, read_order(api, dispatcher, order), "approve")

    session = sign_in(api, login)
    token = session["accessToken"]
    memberships, _ = api.operation("listMyMemberships", 200, token=token)
    selected = [item for item in memberships["items"] if item["organisation"]["id"] == dispatcher.path["organisationId"]]
    require(len(selected) == 1 and selected[0]["id"] == member["id"] and selected[0]["role"]["name"] == "Technician",
            "The Technician chooses the dispatcher's organisation from their own memberships")
    technician = Founder(dispatcher.path, login["userId"], member["id"], login["email"], token)
    assigned, _ = api.operation("listWorkOrders", 200, token=token, path=technician.path,
                                query=f"assigneeId={member['id']}&state=approved")
    require(assigned["total"] == 1 and assigned["items"][0]["id"] == order["id"], "The Technician finds their assigned work")
    task = read_task(api, technician, task)
    task = transition(api, technician, task, "start", task=True)
    require(task["state"] == "in_progress" and read_order(api, technician, order)["state"] == "in_progress",
            "Starting the first task also starts its work order")
    task = transition(api, technician, task, "block", task=True, reason="Site locked")
    require(task["state"] == "blocked" and task["lastReason"] == "Site locked", "The Technician records the blocker")
    task = transition(api, technician, task, "unblock", task=True)
    require(task["state"] == "in_progress" and task["lastReason"] == "Site locked", "Unblocking preserves the previous reason")

    parent = {"type": "task", "id": task["id"]}
    comment = create_comment(api, technician, parent, "Access restored\nInspection done")
    content = b"fitting,result\nA,pass\n"
    attachment = upload_attachment(api, technician, parent, content, "readings.csv", "text/csv")
    comments, _ = api.operation("listComments", 200, token=token, path=technician.path, query=parent_query(parent))
    require(comments["total"] == 1 and comments["items"] == [comment], "The Technician can read their task comment")
    body, _ = api.operation("downloadAttachment", 200, token=token, path=technician.path | {"attachmentId": attachment["id"]})
    require(body == content, "The Technician can read the bytes just attached to the task")
    task = transition(api, technician, task, "finish", task=True, actualMinutes=45)
    require(task["state"] == "done" and task["actualMinutes"] == 45, "The Technician finishes with the minutes worked")
    evidence["witnesses"]["techniciansDayCompleted"] = True
