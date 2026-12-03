from functools import partial

import pytest

from compliance.concurrency import blocked_transactions, transaction_gate, witnessed_race
from compliance.directory_fixtures import add_member, found, member_path, roles
from compliance.http import require
from compliance.test_tracer import case, problem


@case("memberships.last_administrator", ("updateMembership", "validation"))
@pytest.mark.parametrize("first_action", ["demote", "suspend"])
def test_last_administrator_race(api, observer, control, attempt, evidence, first_action):
    first, second = found(api, control), found(api, control)
    starting = roles(api, first)
    added = add_member(api, first, second.email, starting["Administrator"])
    first_member = {"id": first.membership_id, "version": 1}
    demotion = {"roleId": starting["Viewer"]["id"]}
    first_change = demotion if first_action == "demote" else {"state": "suspended"}

    def patch(actor, membership, change):
        return api.operation(
            "updateMembership", (200, 204, 409), token=actor.token, path=member_path(first, membership),
            payload={"version": membership["version"]} | change,
        )

    gate = transaction_gate(attempt.database, r"""
        SELECT id FROM organisations WHERE id = :'org'::bigint FOR UPDATE \gset
    """, org=first.path["organisationId"])
    results = witnessed_race(
        [partial(patch, first, first_member, first_change), partial(patch, second, added, demotion)],
        gate=gate, observe=lambda pid: blocked_transactions(observer, pid, "organisations"), evidence=evidence,
    )
    statuses = [reply.status for _, reply in results]
    winning_status = 204 if first_action == "suspend" and statuses[0] != 409 else 200
    require(sorted(statuses) == [winning_status, 409], "Exactly one Administrator change commits")
    loser = statuses.index(409)
    problem(results[loser][0], "last_administrator")
    if winning_status == 200:
        winner, _ = results[1 - loser]
        require("email" not in winner, "A demoted Administrator loses membership email immediately")

    rows = observer.rows("""
        SELECT membership.id::text, membership.version, membership.state, role.is_administrator
        FROM memberships AS membership JOIN roles AS role
            ON role.organisation_id = membership.organisation_id AND role.id = membership.role_id
        WHERE membership.organisation_id = :'org'::bigint
    """, org=first.path["organisationId"])
    require(len(rows) == 2, "The race preserves both memberships")
    active_admin, = [row for row in rows if row["state"] == "active" and row["is_administrator"]]
    require(active_admin["id"] == [first_member["id"], added["id"]][loser] and active_admin["version"] == 1
            and sum(row["version"] for row in rows) == 3,
            "Only the winner changes and the last active Administrator remains")
    activity = observer.rows("""
        SELECT action, record_id::text, before_values, after_values
        FROM activity_records WHERE organisation_id = :'org'::bigint
          AND record_type = 'membership' AND action <> 'created'
    """, org=first.path["organisationId"])
    require(len(activity) == 1 and activity[0]["record_id"] != active_admin["id"]
            and activity[0]["action"] == ("suspended" if winning_status == 204 else "updated"),
            "Exactly one membership activity record commits with the winning change")
    evidence["witnesses"].update(activeAdministrators=1, changedMemberships=1, activityRecords=1)
