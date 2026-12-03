from hashlib import sha256
import json
from pathlib import Path
from subprocess import run

import pytest

from compliance.contribution_fixtures import multipart, parent_query, upload_attachment, upload_parts
from compliance.directory_fixtures import found
from compliance.http import require
from compliance.test_tracer import case, problem
from compliance.work_fixtures import create_order, create_task, hierarchy, read_order, reject, transition
from wb.runtime.entry import read_json

MAX_FILE_SIZE = 10_000_000
INGRESS_LIMIT = 10_065_536
PNG = b"\x89PNG\r\n\x1a\n"
PDF = b"%PDF-1.7\n"
JPEG = b"\xff\xd8\xff\xe0"
PROBLEM_DIR = Path(__file__).resolve().parents[1] / "contract/nginx-problems"


@pytest.fixture
def attachment_parents(api, control):
    actor = found(api, control)
    customer, project = hierarchy(api, actor)
    order = create_order(api, actor, project)
    task = create_task(api, actor, order, assigneeId=actor.membership_id)
    return actor, customer, project, order, task


def ingress_events(attempt):
    logs = run(["docker", "logs", attempt.active["ingress"]], capture_output=True, check=False)
    require(logs.returncode == 0, "Could not observe nginx access records")
    return [json.loads(line) for line in logs.stdout.splitlines()]


def object_store(attempt):
    credentials = read_json(Path(attempt.active["snapshot"]) / "credentials.json")
    return attempt.runtime.service_runtime(attempt.active, credentials).object_store()


def require_disposition(reply, fallback, extended):
    disposition, *parameters = reply.header("Content-Disposition").split(";")
    require(disposition.strip().lower() == "attachment" and len(parameters) == 2,
            "Download uses attachment disposition with both filename parameters")
    require({parameter.strip() for parameter in parameters} == {
        f'filename="{fallback}"', f"filename*=UTF-8''{extended}",
    }, "Download supplies the exact safe ASCII and RFC 8187 filenames")


@case("attachments.limit-and-exact-stream", ("createAttachment", "positive"), ("createAttachment", "validation"),
      ("downloadAttachment", "positive"), ("deleteAttachment", "positive"))
def test_maximum_upload_and_distinct_limits(api, attachment_parents, attempt, observer, evidence):
    actor, _, project, _, _ = attachment_parents
    parent = {"type": "project", "id": project["id"]}
    before = len(ingress_events(attempt))
    oversized = multipart(upload_parts(parent, b"x" * (MAX_FILE_SIZE + 1)))
    require(len(oversized["raw"]) < INGRESS_LIMIT, "The application rejection fixture fits through ingress")
    reject(api, "createAttachment", actor, actor.path, "attachment_too_large", status=413, **oversized)
    ingress = multipart(upload_parts(parent, b"x" * INGRESS_LIMIT))
    denied, ingress_reply = api.operation("createAttachment", 413, token=actor.token, path=actor.path, **ingress)
    problem(denied, "nginx_payload_too_large")
    require(ingress_reply.body == (PROBLEM_DIR / "413.json").read_bytes(), "nginx returns its exact pinned static problem")

    # Cross the parser's buffer boundary with a near-delimiter line. Clients choose a boundary that does not
    # occur in the content (RFC 2046 §5.1.1), so the line resembles the delimiter without containing the boundary.
    prefix = PNG + b"z" * 8176 + b"\r\n --wb-compliance-attachment--not-a-delimiter\r\n"
    content = prefix + bytes(MAX_FILE_SIZE - len(prefix))
    filename = "Fîeld 100%!+ report.png"
    attachment = upload_attachment(api, actor, parent, content, filename, "IMAGE/PNG")
    require((attachment["sizeBytes"], attachment["mediaType"], attachment["fileName"])
            == (MAX_FILE_SIZE, "image/png", filename), "The exact maximum size passes ingress and preserves metadata")
    # Static error pages use an internal redirect, which can rewrite POST to GET in the log.
    events = ingress_events(attempt)[before:]
    require([(event["status"], event["upstream_status"]) for event in events] == [(413, "413"), (413, ""), (201, "201")]
            or [(event["status"], event["upstream_status"]) for event in events] == [(413, "413"), (413, "-"), (201, "201")],
            "nginx access records distinguish the two 413 origins and the accepted upload")

    path = actor.path | {"attachmentId": attachment["id"]}
    downloaded, reply = api.operation("downloadAttachment", 200, token=actor.token, path=path)
    require(downloaded == content and reply.header("Content-Type") == "image/png", "Download preserves original bytes and type")
    require_disposition(reply, "F_eld 100___ report.png", "F%C3%AEeld%20100%25!+%20report.png")
    bindings = {"org": actor.path["organisationId"], "id": attachment["id"]}
    obj, = observer.rows("SELECT object_key FROM attachments WHERE organisation_id = :'org' AND id = :'id'", **bindings)
    store = object_store(attempt)
    store.verify({
        "key": obj["object_key"], "sha256": sha256(content).hexdigest(),
        "sizeBytes": MAX_FILE_SIZE, "mediaType": "image/png",
    })

    api.operation("deleteAttachment", 204, token=actor.token, path=path)
    reject(api, "downloadAttachment", actor, path, "not_found", status=404)
    page, _ = api.operation("listAttachments", 200, token=actor.token, path=actor.path, query=parent_query(parent))
    require(page["total"] == 0 and page["items"] == [], "Delete removes attachment metadata and byte access immediately")
    changes = observer.rows("""
        SELECT action, before_values, after_values FROM activity_records
        WHERE organisation_id = :'org' AND record_type = 'attachment' AND record_id = :'id' ORDER BY id
    """, **bindings)
    values = {"parent": parent, "uploaderId": actor.membership_id, "fileName": filename,
              "mediaType": "image/png", "sizeBytes": MAX_FILE_SIZE}
    require(changes == [
        {"action": "created", "before_values": None, "after_values": values},
        {"action": "deleted", "before_values": values, "after_values": None},
    ], "One activity record per attachment change carries public metadata")
    evidence["witnesses"].update(ingressAndApplication413=True, maximumUploadBytes=MAX_FILE_SIZE,
                                 exactObjectAndStream=True, deletedAccessImmediately=True)


@case("attachments.types-and-parents", ("createAttachment", "positive"), ("listAttachments", "positive"),
      ("downloadAttachment", "positive"))
def test_attachment_types_and_parent_pages(api, attachment_parents):
    actor, _, project, order, task = attachment_parents
    fixtures = [
        ("project", project["id"], PDF + b"\x00\xfa", "plan.pdf", "application/pdf", "application/pdf"),
        ("work_order", order["id"], JPEG + b"\x00\xfd", "site.jpg", "image/jpeg", "image/jpeg"),
        ("task", task["id"], PNG + b"\x00\x00", "meter.png", "image/png", "image/png"),
        ("task", task["id"], b" A\r\nB\n ", " ", 'Text/Plain; charset="UTF-8"', "text/plain"),
        ("task", task["id"], b"a,b\r\n1,2\r\n", "Readings.csv", "text/csv; charset=utf-8", "text/csv"),
    ]
    expected = {}
    for kind, parent_id, content, filename, declaration, media in fixtures:
        parent = {"type": kind, "id": parent_id}
        attachment = upload_attachment(api, actor, parent, content, filename, declaration)
        require(attachment["fileName"] == filename and attachment["mediaType"] == media
                and attachment["sizeBytes"] == len(content), "Metadata reflects the canonical type and original file")
        expected.setdefault((kind, parent_id), []).append(attachment)
        path = actor.path | {"attachmentId": attachment["id"]}
        downloaded, reply = api.operation("downloadAttachment", 200, token=actor.token, path=path)
        require(downloaded == content, "Every admitted type keeps its exact bytes")
        require(reply.header("Content-Type") == media, "The download emits the canonical stored media type")
        if filename == " ":
            require_disposition(reply, "attachment", "%20")

    for (kind, parent_id), items in expected.items():
        parent = {"type": kind, "id": parent_id}
        ordered = sorted(sorted(items, key=lambda row: row["id"]), key=lambda row: row["createdAt"], reverse=True)
        page, _ = api.operation("listAttachments", 200, token=actor.token, path=actor.path,
                                query=parent_query(parent, limit=1))
        past_end, _ = api.operation("listAttachments", 200, token=actor.token, path=actor.path,
                                    query=parent_query(parent, offset=len(items)))
        require(page == {"offset": 0, "limit": 1, "total": len(items), "items": ordered[:1]}
                and past_end == {"offset": len(items), "limit": 25, "total": len(items), "items": []},
                "Attachment totals and ordering use the requested parent before paging")


@case("attachments.multipart-validation", ("createAttachment", "validation"), ("listAttachments", "validation"),
      ("downloadAttachment", "validation"), ("deleteAttachment", "validation"))
def test_invalid_attachments(api, attachment_parents, attempt, observer):
    actor, customer, project, order, task = attachment_parents
    parent = {"type": "task", "id": task["id"]}
    parts = upload_parts(parent)
    baseline = multipart(parts)
    store = object_store(attempt)
    original_keys = set(store.list_keys())
    reject(api, "createAttachment", actor, actor.path, "malformed_request", status=400,
           raw=baseline["raw"][:-10], media=baseline["media"])
    reject(api, "createAttachment", actor, actor.path, "malformed_request", status=400,
           raw=baseline["raw"], media="multipart/form-data")
    # Standard parsers may decode an invalid UTF-8 text part with a fallback charset. The entry then rejects
    # the delivered identifier, so either a malformed request or a parentId validation error is accepted.
    invalid, reply = api.operation("createAttachment", (400, 422), token=actor.token, path=actor.path,
                                   **multipart([parts[0], ("parentId", b"\xff", None, None), parts[2]]))
    if reply.status == 400:
        problem(invalid, "malformed_request")
    else:
        problem(invalid, "validation_failed")
        require(any((error["location"], error["pointer"]) == ("multipart", "parentId") for error in invalid["errors"]),
                "An undecodable parentId is rejected as that field")
    reject(api, "createAttachment", actor, actor.path, "unsupported_media_type", status=415, raw=b"{}", media="application/json")
    for fixture, pointer, code in [
        (parts[:-1], "file", "required"),
        (upload_parts(parent, b""), "file", "out_of_range"),
        (upload_parts(parent, filename=None), "file", "required"),
        (upload_parts(parent, filename="é" * 128), "file", "out_of_range"),
        (upload_parts({"type": "customer", "id": customer["id"]}), "parentType", "invalid_value"),
        (upload_parts({"type": "task", "id": "01"}), "parentId", "invalid_format"),
    ]:
        result = reject(api, "createAttachment", actor, actor.path, "validation_failed", status=422, **multipart(fixture))
        require(any((error["location"], error["pointer"], error["code"]) == ("multipart", pointer, code)
                    for error in result["errors"]), "Invalid multipart part has the expected field classification")
    for content, declaration in [(PNG, "text/plain"), (PDF, "image/png"), (JPEG, "application/pdf"),
                                 (b"Plain text", "image/jpeg"), (b"Text", "application/octet-stream"),
                                 (b"Text", None)]:
        reject(api, "createAttachment", actor, actor.path, "unsupported_media_type", status=415,
               **multipart(upload_parts(parent, content, media=declaration)))
    for query in ("", "parentType=task", "parentType=customer&parentId=1",
                  parent_query(parent, offset="-1"), parent_query(parent, limit=101)):
        reject(api, "listAttachments", actor, actor.path, "invalid_parameters", status=400, query=query)
    for operation in ("downloadAttachment", "deleteAttachment"):
        reject(api, operation, actor, actor.path | {"attachmentId": "01"}, "invalid_parameters", status=400)
    require(not observer.rows("""
        SELECT id FROM attachments WHERE organisation_id = :'org'
        UNION ALL SELECT id FROM activity_records WHERE organisation_id = :'org' AND record_type = 'attachment'
    """, org=actor.path["organisationId"]), "Rejected uploads leave no committed attachment or activity")
    require(not (set(store.list_keys()) - original_keys), "Rejected uploads leave no new objects")
    committed_keys = set()

    def check_parser_outcome(fixture, statuses, media, *, sanitised=False):
        body, reply = api.operation("createAttachment", (201, *statuses), token=actor.token, path=actor.path,
                                    **multipart(fixture))
        if reply.status == 201:
            content, supplied_name = fixture[2][1:3]
            name = body["fileName"]
            require(1 <= len(name.encode("utf-8")) <= 255 and "/" not in name and "\\" not in name
                    and name not in (".", "..") and all(not (ord(c) < 32 or 127 <= ord(c) <= 159) for c in name),
                    "An accepted parser outcome returns a valid filename")
            require((sanitised or name == supplied_name) and body["parent"] == parent
                    and body["mediaType"] == media and body["sizeBytes"] == len(content),
                    "An accepted parser outcome returns the canonical metadata")
            rows = observer.rows("""
                SELECT object_key, file_name, media_type, size_bytes
                FROM attachments WHERE organisation_id = :'org' AND id = :'id'
            """, org=actor.path["organisationId"], id=body["id"])
            require(len(rows) == 1 and (rows[0]["file_name"], rows[0]["media_type"], rows[0]["size_bytes"])
                    == (name, media, len(content)), "An accepted upload commits the returned metadata")
            committed_keys.add(rows[0]["object_key"])
            downloaded, download = api.operation("downloadAttachment", 200, token=actor.token,
                                                 path=actor.path | {"attachmentId": body["id"]})
            require(downloaded == content and download.header("Content-Type") == media,
                    "An accepted parser outcome preserves the bytes and canonical media type")
        require(set(store.list_keys()) - original_keys == committed_keys,
                "New objects match the committed attachment metadata")

    for fixture in (parts + [parts[2]], parts + [parts[0]], parts + [parts[1]],
                    parts + [("extra", b"x", None, None)]):
        check_parser_outcome(fixture, (400, 422), "text/plain")
    # Standard parsers may reduce paths, strip characters or treat a dot name as no filename (contract 1.1.0).
    for name in ("../report.txt", r"folder\file.txt", ".", "..", "a\u0085b.txt"):
        check_parser_outcome(upload_parts(parent, filename=name), (422,), "text/plain", sanitised=True)
    check_parser_outcome(upload_parts(parent, media="text/csv; charset=iso-8859-1"), (415,), "text/csv")
    check_parser_outcome(upload_parts(parent, PNG, "meter.png", "image/png; charset=utf-8"), (415,), "image/png")
    check_parser_outcome([(*parts[0][:3], "application/json"), *parts[1:]], (415,), "text/plain")

    attached = upload_attachment(api, actor, parent)
    parent_order = read_order(api, actor, order)
    transition(api, actor, parent_order, "cancel", reason="Cancelled by customer")
    for stopped in [parent, {"type": "work_order", "id": order["id"]}]:
        reject(api, "createAttachment", actor, actor.path, "lifecycle_conflict", **multipart(upload_parts(stopped)))
    reject(api, "deleteAttachment", actor, actor.path | {"attachmentId": attached["id"]}, "lifecycle_conflict")
    api.operation("updateProject", 200, token=actor.token, path=actor.path | {"projectId": project["id"]},
                  payload={"version": project["version"], "state": "archived"})
    reject(api, "createAttachment", actor, actor.path, "lifecycle_conflict",
           **multipart(upload_parts({"type": "project", "id": project["id"]})))
    api.operation("downloadAttachment", 200, token=actor.token, path=actor.path | {"attachmentId": attached["id"]})


@case("attachments.seeded-object", ("downloadAttachment", "positive"))
def test_download_matches_small_object_bundle(api, attempt, organisations, control, observer):
    organisation = organisations[0]
    org = organisation["organisationId"]
    token = control.token(organisation["roleLogins"]["Administrator"]["userId"])
    row, = observer.rows("""
        SELECT id::text, object_key FROM attachments WHERE organisation_id = :'org' ORDER BY id LIMIT 1
    """, org=org)
    item = next(item for item in attempt.dataset["objects"] if item["key"] == row["object_key"])
    body, reply = api.operation("downloadAttachment", 200, token=token,
                                path={"organisationId": org, "attachmentId": row["id"]})
    require((len(body), sha256(body).hexdigest(), reply.header("Content-Type"))
            == (item["sizeBytes"], item["sha256"], item["mediaType"]), "A Small attachment streams its sealed object bytes")


@case("attachments.storage-read-failures", ("downloadAttachment", "validation"))
def test_unavailable_and_short_objects(api, attachment_parents, attempt, control, evidence):
    actor, _, project, _, _ = attachment_parents
    store = object_store(attempt)
    expected_size = 128 * 1024
    prefix = b"File starts here\n"
    paths = []
    for kind in ("missing", "short"):
        key = f"compliance/storage-failure/{actor.path['organisationId']}/{kind}"
        path = f"/{store.bucket}/{key}"
        if kind == "short":
            with store.request("PUT", path, source=prefix, size=len(prefix), sha=sha256(prefix).hexdigest(),
                               media_type="text/plain") as response:
                require(response.status == 200, "Could not stage the short object fixture")
        identity = control.execute("""
            INSERT INTO attachments (organisation_id, project_id, uploader_membership_id, object_key,
                                     file_name, media_type, size_bytes)
            VALUES (:'org', :'project', :'member', :'key', 'inspection.txt', 'text/plain', :'size')
            RETURNING id::text
        """, org=actor.path["organisationId"], project=project["id"], member=actor.membership_id,
            key=key, size=expected_size)
        paths.append(actor.path | {"attachmentId": identity})

    body, reply = api.operation("downloadAttachment", (500, 503), token=actor.token, path=paths[0])
    problem(body, "internal_error" if reply.status == 500 else "service_unavailable")
    require(reply.header("Content-Disposition") is None, "Failure to open stored bytes is a problem before headers")

    body, reply = api.operation("downloadAttachment", (200, 500, 503), token=actor.token,
                                path=paths[1], allow_incomplete=True)
    if reply.status == 200:
        require(body == prefix and len(body) < expected_size, "An interrupted response contains only a prefix of the bytes")
        if reply.header("Content-Length") == str(expected_size):
            require(not reply.complete, "The HTTP client observes a stream that ended before its declared length")
    else:
        problem(body, "internal_error" if reply.status == 500 else "service_unavailable")
    evidence["witnesses"].update(missingObjectRejectedBeforeHeaders=True, shortObjectStatus=reply.status,
                                 shortHttpTransfer=not reply.complete)
