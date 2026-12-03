from urllib.parse import urlencode

from compliance.http import require

BOUNDARY = "wb-compliance-attachment-boundary"


def multipart(parts):
    """Preserve order, duplicate names and raw filename bytes in wire tests."""
    raw = bytearray()
    for name, value, filename, media in parts:
        raw.extend(f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"{name}\"".encode())
        if filename is not None:
            raw.extend(b'; filename="' + filename.encode("utf-8").replace(b'"', b'\\"') + b'"')
        raw.extend(b"\r\n")
        if media is not None:
            raw.extend(f"Content-Type: {media}\r\n".encode())
        raw.extend(b"\r\n" + value + b"\r\n")
    raw.extend(f"--{BOUNDARY}--\r\n".encode())

    return {"raw": bytes(raw), "media": f'multipart/form-data; boundary="{BOUNDARY}"'}


def upload_parts(parent, content=b"Inspection passed\n", filename="inspection.txt", media="text/plain"):
    return [
        ("parentType", parent["type"].encode(), None, None),
        ("parentId", parent["id"].encode(), None, None),
        ("file", content, filename, media),
    ]


def parent_query(parent, **parameters):
    return urlencode({"parentType": parent["type"], "parentId": parent["id"]} | parameters)


def create_comment(api, actor, parent, body="Inspect the fittings."):
    comment, reply = api.operation("createComment", 201, token=actor.token, path=actor.path,
                                   payload={"parent": parent, "body": body})
    require(reply.header("Location") == f"/organisations/{actor.path['organisationId']}/comments/{comment['id']}",
            "Comment creation returns the canonical item URI")
    require(comment["parent"] == parent and comment["author"]["id"] == actor.membership_id
            and comment["version"] == 1 and comment["createdAt"] == comment["updatedAt"],
            "A new comment has the requested parent, caller and initial version")
    return comment


def upload_attachment(api, actor, parent, *args):
    attachment, reply = api.operation("createAttachment", 201, token=actor.token, path=actor.path,
                                      **multipart(upload_parts(parent, *args)))
    require(reply.header("Location")
            == f"/organisations/{actor.path['organisationId']}/attachments/{attachment['id']}",
            "Attachment creation identifies the byte stream in Location")
    require(attachment["parent"] == parent and attachment["uploader"]["id"] == actor.membership_id
            and attachment["createdAt"] == attachment["updatedAt"], "Attachment metadata identifies its parent and uploader")
    return attachment
