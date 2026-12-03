"""Report requirements and seeded stock before attempting a full allocation."""
from collections import Counter, defaultdict
from datetime import timedelta

from wb.benchmark.planner import intervals
from wb.benchmark.schedule import MAX_RATE, SIZES, phases, requirements
from wb.dataset.model import SCALES

SCALE_COUNTS = {
    name: Counter("largest" if org.name.endswith("-largest") else org.name for org in scale.organisations)
    for name, scale in SCALES.items()
}
TASK_GUARDS = frozenset(("edit_to_do", "schedule", "reassign", "start", "finish", "block", "unblock"))
REUSABLE = frozenset(("active_project", "project_30_days", "organisation_30_days", "organisation_90_days"))


def guarded_supply(org, guard, role):
    rows = org.stock[guard]
    if guard in ("project_30_days", "organisation_30_days", "organisation_90_days"):
        closed = [row for row in org.records["work_orders"].values() if row["closed"]]
        return len({row["project"] for row in closed}) if guard == "project_30_days" else len(closed)
    if guard == "unread_notification":
        return sum(org.records["memberships"][row["recipient"]]["role"] == role for row in rows)
    if guard == "approve_with_headroom":
        values = defaultdict(list)
        for order in rows:
            values[order["project"]].append(org.value[order["id"]])
        total = 0
        for project, estimates in values.items():
            headroom = org.headroom(project)
            for estimate in sorted(estimates):
                if estimate > headroom:
                    break
                headroom -= estimate
                total += 1
        return total
    if guard == "schedule_overlap":
        eligible = {row["order"] for row in rows}
        starts = tuple(intervals(org.today, org.zone))
        free = sum(
            not any(begin < start + timedelta(minutes=30) and start < end
                    for begin, end in org.intervals[member["id"]])
            for role in ("Administrator", "Manager", "Technician")
            for member in org.role[role]
            for start in starts
        )
        return min(len(eligible) // 2, free)
    if guard in TASK_GUARDS:
        if role == "Technician":
            rows = [row for row in rows if org.records["memberships"][row["assignee"]]["role"] == role]
        return len({row["order"] for row in rows})
    return len(rows)


def stock_report(seed, rates, catalogs, ceiling=MAX_RATE * 10):
    report = {"version": 1, "seed": str(seed), "rates": []}
    for rate in rates:
        candidates = {
            "hold": phases(rate),
            "overload": phases(rate, overload=True, ceiling=ceiling),
        }
        # The longest schedule can have fewer arrivals (the overload shape
        # lasts longer but is mostly below base). Keep both requirements.
        counts = {kind: requirements(seed, attempt) for kind, attempt in candidates.items()}
        result = {
            "rate": candidates["hold"][-1].record()["rate"],
            "phases": {kind: [phase.record() for phase in attempt] for kind, attempt in candidates.items()},
            "scales": {},
        }
        for scale, distribution in SCALE_COUNTS.items():
            catalog = catalogs.get(scale)
            result["scales"][scale] = {
                "datasetRevision": catalog.manifest["revision"] if catalog else None,
                "datasetAvailable": catalog is not None,
                "organisationSizes": {},
            }
            for size in SIZES:
                keys = sorted(set().union(*(part[size] for part in counts.values())))
                supplies = []
                for operation, guard, role in keys:
                    demand = {kind: values[size][operation, guard, role] for kind, values in counts.items()}
                    by_org = ({str(org.id): guarded_supply(org, guard, role) for org in catalog.by_size[size]}
                              if catalog else None)
                    total = sum(by_org.values()) if by_org is not None else None
                    independent = max(demand.values())
                    supplies.append({
                        "operation": operation, "guard": guard, "role": role,
                        "arrivalsOrPairs": demand, "independentRequired": (1 if guard in REUSABLE else independent),
                        "available": total, "availableByOrganisation": by_org,
                    })
                result["scales"][scale]["organisationSizes"][size] = {
                    "organisations": distribution[size], "stock": supplies,
                }
        report["rates"].append(result)
    return report
