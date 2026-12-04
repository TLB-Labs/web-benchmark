"""Bind publication approval to the execution ledger and exact frozen inputs."""

from hashlib import sha256

from wb.benchmark.plan_io import encode
from wb.campaign.protocol import BLOCKS
from wb.deployment.evidence import BUILD_REPEATS, START_REPEATS
from wb.results.format import index_unique, require, validate
from wb.results.verify import reference_rates


def execution_digest(bundle):
    # Re-analysis and price refreshes reuse the same execution receipt.
    campaign = {key: value for key, value in bundle.campaign.items() if key != "analysisCommit"}
    return sha256(encode({
        "campaign": campaign, "blocks": bundle.records["block"], "conditions": bundle.records["condition"],
        "attempts": [{"id": row["id"], "evidenceSha256": row["evidenceSha256"]} for row in
                     sorted(bundle.attempts.values(), key=lambda row: row["actualOrder"])],
    }).encode()).hexdigest()


def check_gates(bundle, gates, *, prices=None):
    validate("gates", gates)
    campaign = bundle.campaign
    require((gates["campaignId"], gates["campaignCommit"], gates["datasetManifestSha256"]) == (
        campaign["campaignId"], campaign["benchmarkCommit"], campaign["dataset"]["manifestSha256"],
    ), "publication gates belong to a different campaign, source revision or dataset")
    require(gates["officialRun"]["verdict"] == gates["kind"]
            and gates["officialRun"]["campaignRecordSha256"] == execution_digest(bundle),
            "official run receipt does not cover these execution records")
    scoped = index_unique(gates["entries"], lambda row: (row["entry"], row["allocation"]))
    require(scoped.keys() == {(entry, allocation) for entry in campaign["entries"] for allocation in campaign["allocations"]},
            "passed review and qualifying evidence must cover the exact campaign roster and allocations")
    for (entry, allocation), row in scoped.items():
        qualified = campaign["qualification"].get(f"{entry}/{allocation}")
        require(qualified is not None and qualified == row["qualification"] and all(
            row[key] == qualified[key] for key in ("configurationSha256", "reviewedInputSha256", "entryRevision")
        ), "passed review or frozen configuration differs from qualifying evidence")
    require(campaign["finishedAt"] is not None and all(row["finalized"] for row in bundle.attempts.values()),
            "publishing requires a completed campaign and finalized attempts")
    if gates["kind"] == "official":
        require(all(number in bundle.blocks for number in range(1, BLOCKS + 1)) and prices is not None
                and campaign["dataset"]["scale"] in ("growth", "enterprise")
                and "revisionRecordSha256" in campaign["dataset"] and campaign["calibrationSha256"] is not None,
                "official publication requires five blocks, the official dataset, calibration and pinned prices")
        require(all(row.get("sourceRow") for row in prices["rows"]), "official prices require provider source rows")
        references = {(row["blockId"], row["entry"], row["offeredRate"]) for row in bundle.conditions.values()
                      if row["executionGroup"] == "reference"}
        require(references == {(block, entry, offered) for block in range(1, BLOCKS + 1)
                               for entry in campaign["entries"] for offered in reference_rates(campaign)},
                "official publication requires the fixed baseline reference schedule for every entry")
        check_deployment(bundle)
        for (entry, allocation), gate in scoped.items():
            frozen = campaign.get("frozen", {}).get(f"{entry}/{allocation}")
            require(frozen and frozen["receiptSha256"] == gate["freeze"]["sha256"],
                    "freeze receipt differs from the campaign frozen configuration")
            review = campaign["entries"][entry]["review"]
            scope = review.get("scope", {})
            require(review.get("status") == "passed" and scope.get("profile") == campaign["profile"]
                    and scope.get("entryRevision") == gate["entryRevision"]
                    and scope.get("allocations", {}).get(allocation) == gate["reviewedInputSha256"],
                    "Git entry review does not pass for the exact frozen configuration")
        for condition in bundle.conditions.values():
            require(condition["skipReason"] or condition["attempts"], "official condition is missing attempt evidence")
            for identity in condition["attempts"]:
                attempt = bundle.attempts[identity]
                if attempt["classification"]["observed"] == "incomplete":
                    continue
                entry = campaign["entries"][condition["entry"]]
                require(attempt["qualification"] is not None and attempt["session"]
                        and attempt["configuration"].get("entryManifestSha256") == entry["manifestSha256"]
                        and attempt["configuration"].get("commit") == campaign["harnessCommit"]
                        and attempt["configuration"].get("review", {}).get("status") == "passed"
                        and bool(attempt["configuration"].get("images"))
                        and all(key in attempt["session"] for key in ("environmentSha256", "recheckSha256",
                                                                     "plannedCalibrationSha256", "calibrationSha256"))
                        and attempt["session"]["plannedCalibrationSha256"] == campaign["calibrationSha256"],
                        "official measurement lacks pinned runtime or session evidence")


def check_deployment(bundle):
    require(bundle.deployment.keys() == bundle.campaign["entries"].keys(),
            "official publication requires deployment evidence for every entry")
    for record in bundle.deployment.values():
        require(len(record["builds"]) == BUILD_REPEATS and len(record["starts"]) == START_REPEATS,
                "official publication requires three cold builds and ten cold starts per entry")
    compared = set()
    for attempt in bundle.attempts.values():
        condition = bundle.conditions[attempt["conditionId"]]
        if condition["allocation"] != "baseline" or attempt["classification"]["observed"] == "incomplete":
            continue
        entry = condition["entry"]
        deployment = bundle.deployment[entry]
        configuration = attempt["configuration"]
        expected = {name: image["image"] for name, image in configuration["images"].items()}
        expected["nginx"] = configuration["processes"]["nginx"]["manifestDigest"]
        actual = {name: image["manifestDigest"] for name, image in deployment["images"].items()}
        require(deployment["buildKey"] == configuration["buildKey"] and actual == expected,
                "deployment images do not match the measured baseline")
        compared.add(entry)
    require(compared == bundle.deployment.keys(), "deployment evidence lacks a measured baseline for every entry")
