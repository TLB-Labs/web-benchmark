"""Regenerate the checked-in synthetic catalog and evidence. Open index.html to use the prototype."""
import hashlib
import json
import statistics
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent
DATE = "2026-12-03"
RATES = [10, 50, 200]
WARNING = "PLACEHOLDER DATA — NOT RESULTS"

# Stable entry IDs, published version/commit, runtime, channel, and fixture behavior.
ROSTER = [
    ("laravel-fpm", "Laravel", "PHP", "13.45.0", "PHP 8.5.13 · PHP-FPM", "stable", 490, "entry", "Synchronous PHP-FPM children. Database connections follow the frozen FPM settings."),
    ("laravel-octane", "Laravel", "PHP", "13.45.0", "PHP 8.5.13 · Octane 2.26.0 · FrankenPHP 1.14.0", "stable", 855, "entry", "Long-lived Octane workers. The source record documents explicit worker recycling."),
    ("symfony-fpm", "Symfony", "PHP", "8.2.0", "PHP 8.5.13 · PHP-FPM", "stable", 620, "entry", "Uses Symfony preload. PHP JIT is off."),
    ("symfony-worker", "Symfony", "PHP", "8.2.0", "PHP 8.5.13 · FrankenPHP 1.14.0 worker mode", "stable", 880, "entry", "Long-lived workers with preload. Worker allocation is frozen for each allocation."),
    ("laravel-rust", "Laravel Rust", "Rust", "0.1.4", "Rust 1.99.0", "beta", 1410, "database", "API tokens and organisation scoping use implementation-owned code. PostgreSQL bounds the baseline result."),
    ("axum", "Axum", "Rust", "0.8.9", "Rust 1.99.0", "stable", 1600, "generator", "The SQL, queue and storage choices are ecosystem dependencies. The calibrated ceiling hides the upper end."),
    ("loco", "Loco", "Rust", "7e2a79d5a4413d7f950068dd865b85ba1f8f5230", "Rust 1.99.0", "dev", 1030, "entry", "An open challenge concerns report readiness accounting in this synthetic result publication."),
    ("go-http", "net/http", "Go", "1.27.4", "Go 1.27.4", "stable", 1550, "storage", "Object storage reached its service limit during an upper candidate."),
    ("gin", "Gin", "Go", "1.12.0", "Go 1.27.4", "stable", 1470, "unresolved", "The higher-rate attempts have incomplete telemetry and no confirmed attribution."),
    ("django", "Django", "Python", "6.1.0", "CPython 3.14 · Gunicorn · DRF", "stable", 250, "entry", "Report readiness uses the configured Celery backend. One high-rate hold misses the objective."),
    ("fastapi", "FastAPI", "Python", "0.135.0", "CPython 3.14 · Uvicorn · SQLModel", "stable", 405, "entry", "SQLModel uses synchronous endpoints. The shared Redis allocation bounds one scaling result."),
]

OPERATION_ROWS = [
    ("GET O/work-orders", 22, "Mixed"),
    ("GET O/work-orders/{id}", 13, "Mixed"),
    ("GET O/work-orders/{id}/tasks", 7, "75% Technician, 25% Manager"),
    ("GET O/tasks/{id}", 5, "75% Technician, 25% Manager"),
    ("GET O/projects/{id}", 5, "Mixed"),
    ("GET O/customers", 4, "Mixed"),
    ("GET O/projects", 3, "Mixed"),
    ("GET O/dashboard", 4, "Mixed"),
    ("GET O/comments", 3, "75% Technician, 25% Manager"),
    ("GET O/notifications", 3, "Mixed"),
    ("GET O/attachments/{id}", 2, "Mixed"),
    ("GET O/activity-log", 1, "90% Manager, 10% Administrator"),
    ("POST O/work-orders", 3, "Manager"),
    ("POST O/work-orders/{id}/tasks", 2, "Manager"),
    ("PATCH O/work-orders/{id}", 4, "Manager"),
    ("PATCH O/tasks/{id}", 4, "Manager"),
    ("POST O/work-orders/{id}/transitions", 2, "Manager"),
    ("POST O/tasks/{id}/transitions", 4, "90% Technician as Assignee, 10% Manager"),
    ("POST O/comments", 4, "75% Technician, 25% Manager"),
    ("POST O/attachments", 3, "75% Technician, 25% Manager"),
    ("DELETE O/attachments/{id}", 0.5, "Manager"),
    ("PATCH O/notifications/{id}", 0.5, "Mixed, as recipient"),
    ("POST O/reports", 0.5, "50% Manager, 50% Viewer"),
    ("POST /session", 0.5, "Seeded Users through the mixed role split"),
]
OPERATIONS = [
    {"id": f"op-{i + 1:02}", "label": label, "share": share, "actors": actors}
    for i, (label, share, actors) in enumerate(OPERATION_ROWS)
]
OPERATIONS.append({"id": "report-ready", "label": "Report readiness", "share": None, "actors": "Background work from POST O/reports"})

ALLOCATIONS = [
    {"id": "baseline", "label": "6 cores / 4 GiB", "logical_cpus": 12, "kind": "Baseline"},
    {"id": "core", "label": "2 cores / 4 GiB", "logical_cpus": 4, "kind": "Core scaling"},
    {"id": "memory", "label": "6 cores / 1 GiB", "logical_cpus": 12, "kind": "Memory scaling"},
]
PROFILES = [
    {"id": "idiomatic-production", "label": "Idiomatic production"},
    {"id": "controlled-sql", "label": "Controlled-SQL"},
    {"id": "optimised", "label": "Optimised"},
]
PROVIDERS = [
    {"id": "ec2", "label": "EC2 M7i", "region": "US East (Ohio)", "price_date": DATE,
     "plans": [{"id": f"m7i.{size}", "vcpu": cpu, "gib": 4 * cpu, "hourly_usd": price}
               for size, cpu, price in [("large", 2, "0.10080"), ("xlarge", 4, "0.20160"), ("2xlarge", 8, "0.40320"), ("4xlarge", 16, "0.80640"), ("8xlarge", 32, "1.61280")]]},
    {"id": "do", "label": "DigitalOcean Regular General Purpose", "region": "NYC3", "price_date": DATE,
     "plans": [{"id": f"General Purpose {cpu} vCPU", "vcpu": cpu, "gib": 4 * cpu,
                "hourly_usd": price, "monthly_cap_usd": cap}
               for cpu, price, cap in [(2, "0.09375", "63"), (4, "0.18750", "126"), (8, "0.37500", "252"), (16, "0.75000", "504"), (32, "1.50000", "1008")]]},
]
CATALOG_FIGURES = [
    {"id": "capacity", "label": "Capacity bracket", "units": "arrivals/s"},
    {"id": "latency", "label": "Scheduled-to-complete latency", "units": "ms"},
    {"id": "cost", "label": "Application compute estimate", "units": "USD/730 h"},
    {"id": "recovery", "label": "Overload and recovery", "units": "s"},
]

def pin(row, old=False):
    _, framework, _, ref, runtime, channel, *_ = row
    if old and framework == "Laravel Rust":
        ref = "0.1.3"
    if old and framework == "Loco":
        ref = "9da17eecd56bd80a1f26e7eaab6b1c83ca70bc07"
    return {"ref": ref, "runtime": runtime, "channel": channel}


def points(values):
    ordered = sorted(v for v in values if v is not None)
    return {"median": statistics.median(ordered), "min": ordered[0], "max": ordered[-1], "runs": values}


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")


def descriptor(path, label, role, rows=None):
    data = path.read_bytes()
    item = {"id": path.stem, "role": role, "label": label, "href": str(path.relative_to(ROOT)),
            "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "format_version": 1}
    if rows is not None:
        item["rows"] = rows
    return item


def add_evidence(evidence, publication, figure, entry, suffix, runs):
    series_id = f"{figure}.{entry}.{suffix}"
    condition_key = suffix.split(".")[0] if figure == "latency" else suffix
    condition_id = f"{publication}.condition.{figure if figure != 'latency' else 'reference'}.{condition_key}"
    evidence_id = f"{publication}.{series_id}"
    blocks = [f"{publication}.block-{n}" for n in range(1, 6)]
    attempts = [f"{block}.{condition_id}.{entry}.attempt-1" for block in blocks]
    for run, attempt, block in zip(runs, attempts, blocks):
        run.update({"attempt_id": attempt, "block_id": block})
    evidence[evidence_id] = {
        "campaign_id": publication.replace("pub-", "campaign-"),
        "publication_id": publication, "figure_id": figure, "series_id": series_id,
        "condition_id": condition_id, "attempt_ids": attempts, "blocks": runs,
    }
    return {"series_id": series_id, "evidence_id": evidence_id}


def capacity(evidence, pub, entry, allocation, lower, limit):
    good = [
        {"outcome": ("pass" if i != 2 else "entry failure"), "offered": str(lower), "drops": 0,
         "planned": 300 * lower, "observed": 300 * lower,
         "correct_per_second": round(lower * factor, 1), "median_eligible": True}
        for i, factor in enumerate([0.9994, 0.9997, 0.996, 0.9998, 0.9996])
    ]
    tested = lower + max(1, round(lower * .04))
    if limit == "generator" and allocation == "baseline":
        tested = round(lower * .96)
        higher_outcome = "pass"
    else:
        higher_outcome = "entry failure" if limit == "entry" else f"{limit}-limited"
    other = [
        {"outcome": higher_outcome, "offered": str(tested), "planned": 300 * tested,
         "observed": 300 * tested, "median_eligible": False}
        for _ in range(5)
    ]
    if limit == "unresolved":
        other = [
            {"outcome": outcome, "offered": str(tested), "planned": 300 * tested,
             "observed": None, "median_eligible": False}
            for outcome in ["unresolved", "unresolved", "invalid telemetry", "not observed", "not observed"]
        ]
    ref = add_evidence(evidence, pub, "capacity", entry, allocation, good)
    other_ref = add_evidence(evidence, pub, "capacity", entry, allocation + ".candidate", other)
    return {**ref, "candidate": other_ref, "lower": str(lower), "upper": str(tested) if limit == "entry" else None,
            "tested_other": str(tested), "reason": limit, "lower_passes": 4, "lower_determinate": 5,
            "other_determinate": 0 if limit == "unresolved" else 5, "other_attempts": 3 if limit == "unresolved" else 5,
            "throughput": points([row["correct_per_second"] for row in good])}


def reference(evidence, pub, entry, rate, index):
    tails = {}
    for op_index, op in enumerate(OPERATIONS):
        per_run = round(rate * 180 * (op["share"] if op["share"] is not None else .5) / 100)
        counts = [per_run] * 5
        counts[2] -= int(op["id"] == "report-ready" and index == 9)
        if op["id"] == "report-ready":
            base = 300 + index * 15 + rate * .3
        elif op["id"] == "op-24":
            base = 245 + index * 2 + rate * (.03 if index < 9 else .24)
        else:
            base = (9 + index % 4 * 3 + op_index % 6 * 4) * [1.6, .88, 1.2, .88, .63, .53, .62, .56, .58, 2.1, 1.3][index]
            base += rate * [.09, .05, .06, .05, .03, .02, .03, .025, .02, .39, .14][index]
        p95 = [round(base * f, 1) for f in [1.04, .96, 1.11, .98, 1]]
        p99 = [round(v * (1.24 + (index + i) % 4 * .06), 1) for i, v in enumerate(p95)]
        rows = [{"outcome": "observed", "samples": count, "p95_ms": a, "p99_ms": b}
                for count, a, b in zip(counts, p95, p99)]
        ref = add_evidence(evidence, pub, "latency", entry, f"{rate}.{op['id']}", rows)
        tails[op["id"]] = {**ref, "p95": points(p95), "p99": points(p99),
                           "samples": sum(counts), "samples_per_run": counts}
    cpu_high = [3.42, 1.46, 2.73, 1.35, 1.03, .81, .95, .76, .76, 4.16, 2.21][index]
    mem_high = [2.01, 1.58, 1.77, 1.43, .77, .61, .71, .61, .59, 2.62, 1.52][index]
    rows = []
    for block, factor in enumerate([.89, .93, 1.02, .98, 1.04]):
        fail = index == 9 and rate == 200 and block == 2
        p95 = round((15 + cpu_high * rate / 8) * factor, 1) if not fail else 274.3
        cpu = round((.12 + cpu_high * rate / 200) * factor, 2)
        memory = round((.28 + mem_high * (.38 + .62 * rate / 200)) * factor, 2)
        rows.append({"outcome": "entry failure" if fail else "pass", "offered": str(rate),
                     "planned": rate * 180, "observed": rate * 180, "drops": 0,
                     "correct_per_second": round(rate * (.9986 if fail else .9998 + (block % 3) * .0001), 2),
                     "p95_ms": p95, "p99_ms": round(p95 * 1.47, 1),
                     "busy_logical_cpus": cpu, "memory_peak_gib": memory,
                     "application_cpu_ms_per_completion": round(cpu * 830 / rate, 2),
                     "postgres_busy_logical_cpus": round((.14 + rate * .009) * factor, 2),
                     "redis_busy_logical_cpus": round(rate * .0006 * factor, 2) if index in [0, 1, 9, 10] else None,
                     "storage_busy_logical_cpus": round(rate * .002 * factor, 2),
                     "generator_busy_logical_cpus": round((.05 + rate * .001) * factor, 2)})
        row = rows[-1]
        row["all_services_busy_logical_cpus"] = round(cpu + row["postgres_busy_logical_cpus"] +
                                                     (row["redis_busy_logical_cpus"] or 0) + row["storage_busy_logical_cpus"], 2)
    ref = add_evidence(evidence, pub, "latency", entry, f"{rate}.all", rows)
    cost_ref = {"series_id": f"cost.{entry}.{rate}", "evidence_id": ref["evidence_id"]}
    passing = [r for r in rows if r["outcome"] == "pass"]
    return {**ref, "latency": points([r["p95_ms"] for r in rows]), "latency_p99": points([r["p99_ms"] for r in rows]),
            "throughput": points([r["correct_per_second"] for r in rows]),
            "cpu_per_completion": points([r["application_cpu_ms_per_completion"] for r in rows]),
            "peak_memory": points([r["memory_peak_gib"] for r in rows]),
            "samples": sum(r["observed"] for r in rows), "holds": len(rows), "passes": len(passing), "tails": tails,
            "compute": {**cost_ref, "measurements": [{"cpu": r["busy_logical_cpus"], "gib": r["memory_peak_gib"]}
                                                     for r in passing]},
            "services": {key: max(r[key] for r in rows if r[key] is not None) if any(r[key] is not None for r in rows) else None
                         for key in ["busy_logical_cpus", "postgres_busy_logical_cpus", "redis_busy_logical_cpus",
                                     "storage_busy_logical_cpus", "all_services_busy_logical_cpus", "generator_busy_logical_cpus"]}}


def make_entry(row, index, pub, profile, evidence, historical):
    entry, framework, language, _, _, _, base, limit, note = row
    published_pin = pin(row, old=historical)
    if historical and entry == "loco":
        note = "The historical pin used an earlier configuration of the PostgreSQL queue."
    capacities = {}
    allocation_ids = ["baseline"] if profile == "controlled-sql" else [a["id"] for a in ALLOCATIONS]
    for alloc in allocation_ids:
        factor = {"baseline": 1, "core": .54, "memory": .78}[alloc]
        lower = round(base * factor * (.95 if historical else 1) * (1.1 if profile == "controlled-sql" else 1))
        reason = limit if alloc == "baseline" else "entry"
        if entry == "fastapi" and alloc == "memory":
            reason = "redis"
        capacities[alloc] = capacity(evidence, pub, entry, alloc, lower, reason)
    references = {} if profile == "controlled-sql" else {
        str(rate): reference(evidence, pub, entry, rate, index) for rate in RATES
    }
    recovery_runs = []
    lower = int(capacities["baseline"]["lower"])
    spike = min(1600, round(lower * 1.25))
    confirmed = capacities["baseline"]["upper"] is not None and spike >= int(capacities["baseline"]["upper"])
    for block in range(5):
        seconds = [60, 60, 120, 60, 120][(index + block) % 5]
        if entry in ["django", "gin"] and block == 1:
            seconds = None
        recovery_runs.append({"outcome": "recovered" if seconds else "unrecovered", "seconds": seconds})
    rec_ref = None if profile == "controlled-sql" else add_evidence(evidence, pub, "recovery", entry, "baseline", recovery_runs)
    source = f"records.html?entry={entry}&publication={pub}"
    return {
        "id": entry, "name": framework, "language": language, "published_pin": published_pin,
        "review": {"kind": "Human-reviewed (PHP)" if language == "PHP" else "Independent agent review (cited sources)",
                   "status": "passed", "href": source + "#review", "tuning_href": source + "#tuning"},
        "qualification": {"status": "qualifying", "href": source + "#qualification"},
        "known_limitations": [note], "source_record": source + "#source",
        "capacity": capacities, "reference": references,
        "recovery": None if profile == "controlled-sql" else {
            **rec_ref, "base": round(lower * .7), "spike": spike, "clipped": spike < round(lower * 1.25),
            "confirmed": confirmed, "seconds": points([r["seconds"] for r in recovery_runs])},
        "context": {"shared_source_lines": [12500, 12500, 14100, 14100, 13350, 15400, 13200, 16980, 15370, 11250, 12380][index],
                    "migration_lines": [170, 170, 240, 240, 125, 98, 115, 62, 76, 154, 177][index],
                    "config_lines": 290 + index * 32, "direct_dependencies": [8, 10, 10, 10, 12, 8, 9, 10, 11, 12, 8][index],
                    "transitive_dependencies": [88, 94, 69, 69, 203, 177, 209, 23, 45, 36, 51][index],
                    "image_mib": [107, 122, 104, 117, 82, 57, 71, 42, 54, 139, 116][index],
                    "build_seconds": points([round((38 + index % 7 * 17) * f, 1) for f in [1.04, .92, 1]]),
                    "cold_seconds": points([round((.68 + index % 4 * .18) * f, 2) for f in [.95, 1.02, 1, .99, 1.04, .95, 1.06, .98, 1.02, .98]]),
                    "evidence_href": source + "#context"},
    }


def generate():
    data = ROOT / "data"
    data.mkdir(exist_ok=True)
    sets = [
        ("pub-demo-02", "idiomatic-production", "Current", False),
        ("pub-demo-01", "idiomatic-production", "Superseded", True),
        ("pub-demo-sql", "controlled-sql", "Profile filter fixture", False),
    ]
    annotations = [
        {"id": "note-pin", "date": "2026-12-02", "author": "Fixture maintainer", "publication_id": "pub-demo-01",
         "affected_ids": ["laravel-rust", "loco"], "reason": "An earlier campaign used older framework pins.",
         "disposition": "Superseded by pub-demo-02. Historical pins and measurements are retained.",
         "superseded_by": "pub-demo-02", "evidence_href": "records.html?entry=laravel-rust&publication=pub-demo-01#source"},
        {"id": "note-challenge", "date": DATE, "author": "Fixture maintainer", "publication_id": "pub-demo-02",
         "affected_ids": ["loco"], "reason": "A fixture challenge disputes one report readiness classification.",
         "disposition": "Open challenge. Loco is held from current comparisons. Its original review and evidence remain visible.",
         "hold": True, "evidence_href": "records.html?entry=loco&publication=pub-demo-02#challenge"},
        {"id": "note-spread", "date": DATE, "author": "Fixture maintainer", "publication_id": "pub-demo-02",
         "affected_ids": ["gin"], "reason": "Two upper candidate attempts were never observed after an incomplete capture.",
         "disposition": "Added a coverage clarification. The published capacity bracket is unchanged.",
         "evidence_href": "records.html?entry=gin&publication=pub-demo-02#source"},
    ]
    catalog = {"format_version": 1, "notice": WARNING, "profiles": PROFILES, "default_profile": "idiomatic-production",
               "current_pins": {row[0]: pin(row) for row in ROSTER}, "annotations": annotations, "publications": []}
    local = {}
    for pub, profile, status, old in sets:
        evidence = {}
        roster = ROSTER if profile == "idiomatic-production" and not old else (
            [ROSTER[0], ROSTER[4], ROSTER[6]] if old else [ROSTER[0], ROSTER[4]]
        )
        entries = [make_entry(row, ROSTER.index(row), pub, profile, evidence, old) for row in roster]
        filename = data / f"{pub}.json"
        evidence_file = data / f"{pub}-evidence.json"
        summary = {"format_version": 1, "notice": WARNING, "id": pub, "campaign_id": pub.replace("pub-", "campaign-"),
                   "profile": profile, "profile_rules_revision": f"{profile}/1", "dataset_scale": "Enterprise",
                   "dataset_revision": "enterprise-demo-r1", "workload": "Field service mix", "workload_revision": "mixed-demo-r1",
                   "allocations": ALLOCATIONS if profile == "idiomatic-production" else ALLOCATIONS[:1],
                   "reference_rates": [str(rate) for rate in RATES] if profile == "idiomatic-production" else [],
                   "generator_ceiling": "1600", "operations": OPERATIONS, "price_tables": PROVIDERS,
                   "figures": CATALOG_FIGURES, "entries": entries}
        write_json(filename, summary)
        local[str(filename.relative_to(ROOT))] = summary
        evidence_payload = {"notice": WARNING, "format_version": 1, "series": evidence}
        write_json(evidence_file, evidence_payload)
        evidence_file.with_suffix(".js").write_text("window.FILE_EVIDENCE = " +
            json.dumps(evidence_payload, ensure_ascii=False, separators=(",", ":")) + ";\n", encoding="utf-8")
        summary_download = descriptor(filename, "Publication summary · JSON", "summary")
        evidence_download = descriptor(evidence_file, "Attempt and figure evidence · JSON", "evidence", len(evidence))
        manifest_file = data / f"{pub}-manifest.json"
        write_json(manifest_file, {"format_version": 1, "notice": WARNING, "publication_id": pub,
                                   "campaign_id": summary["campaign_id"], "downloads": [summary_download, evidence_download]})
        bundle = data / f"{pub}-bundle.zip"
        with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in (filename, evidence_file, manifest_file):
                member = zipfile.ZipInfo(path.name, (2026, 12, 3, 0, 0, 0))
                archive.writestr(member, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        catalog["publications"].append({"id": pub, "profile": profile, "state": status, "date": "2026-12-01" if old else DATE,
                                        "summary_href": summary_download["href"],
                                        "downloads": [descriptor(bundle, "Bulk fixture bundle · ZIP", "bulk"),
                                                      descriptor(manifest_file, "SHA-256 manifest · JSON", "manifest"),
                                                      summary_download, evidence_download]})
        # The direct-file fallback includes the small summaries. Evidence stays in its downloadable JSON file.
    write_json(data / "catalog.json", catalog)
    local["data/catalog.json"] = catalog
    (data / "file-fallback.js").write_text("window.FILE_FIXTURES = " +
        json.dumps(local, ensure_ascii=False, separators=(",", ":")) + ";\n", encoding="utf-8")


if __name__ == "__main__":
    generate()
