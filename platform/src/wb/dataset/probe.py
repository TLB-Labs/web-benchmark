from hashlib import sha256
import secrets

from wb.dataset.storage import DatasetError


def issue_bearer(database, manifest):
    """Issue a normal 24-hour token on a disposable copy before the cold-start clock begins."""
    probe = manifest["coldStartProbe"]
    login = probe["login"]
    bearer = secrets.token_urlsafe(32)
    digest = sha256(bearer.encode("ascii")).hexdigest()
    inserted = database.query("""
        INSERT INTO public.tokens (user_id, digest, issued_at, expires_at, created_at, updated_at)
        SELECT u.id, :'digest', statement_timestamp(), statement_timestamp() + interval '24 hours',
            statement_timestamp(), statement_timestamp()
        FROM public.users u JOIN public.memberships m ON m.user_id = u.id
        JOIN public.work_orders w ON w.organisation_id = m.organisation_id
        WHERE u.id = :'user_id'::bigint AND u.email = :'email' AND m.state = 'active'
            AND m.id = :'membership_id'::bigint AND w.organisation_id = :'organisation_id'::bigint
            AND w.id = :'work_order_id'::bigint
            AND EXISTS (
                SELECT 1 FROM public.tasks t
                WHERE (t.organisation_id, t.work_order_id) = (w.organisation_id, w.id)
                    AND t.assignee_membership_id = m.id
            )
        RETURNING id;
    """, "--quiet", "--set", f"digest={digest}", "--set", f"user_id={login['userId']}",
        "--set", f"email={login['email']}", "--set", f"membership_id={login['membershipId']}",
        "--set", f"organisation_id={probe['organisationId']}", "--set", f"work_order_id={probe['workOrderId']}")
    if not inserted.strip().isdigit():
        raise DatasetError("cold-start fixture membership or visible work order missing")
    return bearer
