"""Deterministic v1 summaries derived from validated attempt records."""

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import combinations
from statistics import median

from wb.benchmark.schedule import rate_tenths
from wb.campaign.protocol import BLOCKS, confirmation
from wb.results.compute import compute
from wb.results.format import VERSION, index_unique, rate, require

TIE = Decimal("0.05")


def describe(values):
    return {"samples": len(values), "median": median(values), "min": min(values), "max": max(values)} if values else {
        "samples": 0, "median": None, "min": None, "max": None,
    }


def summarize(campaign, conditions, attempts, phases, prices=None, *, sizing_by_attempt=None, deployment=None):
    sizing_by_attempt = sizing_by_attempt or {}
    grouped = defaultdict(list)
    for row in conditions:
        grouped[row["entry"], row["allocation"], row["executionGroup"], row["offeredRate"]].append(row)
    results = []
    capacity = defaultdict(dict)
    pairs = {(entry, allocation) for entry in campaign["entries"] for allocation in campaign["allocations"]}
    for (entry, allocation, group, offered), rows in sorted(grouped.items(), key=lambda item: (
        *item[0][:3], Decimal(item[0][3] or 0),
    )):
        attempted = [attempts[identity] for row in rows for identity in row["attempts"]]
        selected = [attempts[row["attempts"][-1]] for row in rows if row["attempts"]]
        if group == "confirmation" and offered:
            capacity[entry, allocation][rate_tenths(offered)] = [
                attempt["classification"] for attempt in selected
                if attempt["classification"]["lower_bound"] or attempt["classification"]["upper_bound"]
            ]
        metrics, evidence = defaultdict(list), defaultdict(list)
        sizing = []
        for attempt in selected:
            identity = attempt["id"]
            flags = attempt["classification"]
            hold = phases.get((identity, "hold"))
            if hold and flags["foreground_medians"]:
                count = hold["counts"]["correct"]
                collect(metrics, evidence, identity, "correctCompletionsPerSecond", count / hold["durationSeconds"])
                if hold["foreground"]:
                    collect(metrics, evidence, identity, "p95NS", hold["foreground"]["pooled"].get("p95NS"))
                resources = attempt["resources"]
                if flags["resource_medians"] and count and "cpuMicroseconds" in resources:
                    collect(metrics, evidence, identity, "cpuMicrosecondsPerCorrectCompletion",
                            resources["cpuMicroseconds"] / count)
                if flags["memory_peak"]:
                    collect(metrics, evidence, identity, "peakBytes", resources.get("peakBytes"))
                if (group == "reference" and flags["determinate"] and flags["observed"] == "pass"
                        and flags["resource_medians"] and flags["memory_peak"] and identity in sizing_by_attempt):
                    sizing.append({"attemptId": identity, **sizing_by_attempt[identity]})
            if flags["recovery"]:
                collect(metrics, evidence, identity, "recoverySeconds", attempt["overload"].get("recoverySeconds"))
        flags = [attempt["classification"] for attempt in selected]
        passes = sum(flag["observed"] == "pass" and flag["determinate"] for flag in flags)
        determinate = sum(flag["determinate"] for flag in flags)
        result = {
            "id": f"{group}/{entry}/{allocation}/{offered or 'unavailable'}",
            "conditionIds": [row["id"] for row in rows], "attemptIds": [row["id"] for row in attempted],
            "selectedAttemptIds": [row["id"] for row in selected],
            "entry": entry, "allocation": allocation, "executionGroup": group, "offeredRate": offered,
            "passes": passes, "determinate": determinate, "scheduled": len(rows),
            "skips": sorted({row["skipReason"] for row in rows if row["skipReason"]}),
            "metrics": {name: describe(values) | {"attemptIds": evidence[name]} for name, values in metrics.items()},
        }
        if group == "reference" and allocation == "baseline":
            result["applicationCompute"] = compute(sizing, prices, determinate, passes, skips=result["skips"])
        results.append(result)
    brackets = []
    for entry, allocation in sorted(pairs):
        check = confirmation(capacity[entry, allocation])
        rows = [row for row in results if row["entry"] == entry and row["allocation"] == allocation]
        lower = rate(check["lower"])
        confirmed = next((row for row in rows if row["executionGroup"] == "confirmation" and row["offeredRate"] == lower), {})
        reported_probes = [row for row in rows if row["executionGroup"] == "search"]
        limits = {
            attempts[a]["classification"]["attribution"] for row in rows
            if row["executionGroup"] in ("search", "confirmation") for a in row["selectedAttemptIds"]
            if attempts[a]["classification"]["attribution"].endswith("-limited")
            or attempts[a]["classification"]["attribution"] == "unresolved"
        }
        upper_reasons = (sorted(limits) or check["upperOpenReasons"]) if check["upper"] is None else None
        brackets.append({
            "entry": entry, "allocation": allocation, "lower": lower, "upper": rate(check["upper"]),
            "width": rate(check["width"]), "lowerOpenReasons": ["no-confirmed-passing-rate"] if lower is None else None,
            "upperOpenReasons": upper_reasons, "rates": {rate(key): val for key, val in check["rates"].items()},
            "seriesIds": [row["id"] for row in rows if row["executionGroup"] == "confirmation"],
            "searchSeriesIds": [row["id"] for row in reported_probes],
            "medianCorrectCompletionsPerSecond": confirmed.get("metrics", {}).get("correctCompletionsPerSecond", {}).get("median"),
        })
    return {
        "formatVersion": VERSION, "analysisVersion": 2, "campaignId": campaign["campaignId"],
        "analysisCommit": campaign["analysisCommit"], "profile": campaign["profile"], "dataset": campaign["dataset"],
        "percentile": "nearest-rank", "tiesBelowFraction": "0.05",
        "units": {"offeredRate": "arrivals/s", "correctCompletionsPerSecond": "completions/s", "p95NS": "ns",
                  "cpuMicrosecondsPerCorrectCompletion": "us/completion", "peakBytes": "B", "recoverySeconds": "s"},
        "referenceRates": {"low": "10", "medium": "50", "high": None if campaign["referenceHigh"] in (None, "0")
                           else campaign["referenceHigh"], "pilotLowest": campaign.get("pilotLowest")},
        **(deployment or {}),
        "series": results, "capacityBrackets": brackets, "referenceTies": ties(results),
    }


def collect(metrics, evidence, attempt, key, value):
    if value is not None:
        metrics[key].append(value)
        evidence[key].append(attempt)


def ties(results):
    comparable = defaultdict(list)
    for row in results:
        if row["executionGroup"] == "reference" and row["offeredRate"] and row["determinate"] == BLOCKS:
            comparable[row["allocation"], row["offeredRate"]].append(row)
    findings = []
    for rows in comparable.values():
        for left, right in combinations(rows, 2):
            for metric in sorted(left["metrics"].keys() & right["metrics"].keys()):
                a, b = sorted(Decimal(str(row["metrics"][metric]["median"])) for row in (left, right))
                if a == b or (a > 0 and (b - a) / a < TIE):
                    findings.append({"metric": metric, "seriesIds": [left["id"], right["id"]]})
    return findings


def validate_prices(prices):
    require(datetime.fromisoformat(prices["verifiedAt"]).utcoffset() == timedelta(0),
            "price snapshot verification date must be UTC")
    index_unique(prices["rows"], lambda row: (row["provider"], row["sku"]))
    require({row["provider"] for row in prices["rows"]} == {"ec2", "digitalocean"}, "price snapshot omits a provider")
    require(all((row["region"], row["monthlyCapUSD"] is None) ==
                (("us-east-2", True) if row["provider"] == "ec2" else ("nyc3", False)) for row in prices["rows"]),
            "price region or monthly cap differs from the pricing model")
