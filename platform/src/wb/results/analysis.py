"""Deterministic v1 summaries derived from validated attempt records."""

from collections import defaultdict
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from itertools import combinations
from statistics import median

from wb.benchmark.schedule import rate_tenths
from wb.campaign.protocol import BLOCKS, confirmation
from wb.results.format import VERSION, index_unique, rate, require

TIE = Decimal("0.05")
GIB = 2**30
MONTH = Decimal(730)


def describe(values):
    return {"samples": len(values), "median": median(values), "min": min(values), "max": max(values)} if values else {
        "samples": 0, "median": None, "min": None, "max": None,
    }


def exact(value):
    return format(value, "f")


def summarize(campaign, conditions, attempts, phases, prices=None):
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
                if flags["resource_medians"] and flags["memory_peak"] and all(
                    key in resources for key in ("peak30SecondBusyCPUs", "peakBytes")
                ):
                    sizing.append({"attemptId": identity, "busyCPUs": resources["peak30SecondBusyCPUs"],
                                   "peakBytes": resources["peakBytes"]})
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
        if group == "reference":
            result["applicationCompute"] = compute(sizing, prices, determinate, passes)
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
        "formatVersion": VERSION, "analysisVersion": 1, "campaignId": campaign["campaignId"],
        "analysisCommit": campaign["analysisCommit"], "profile": campaign["profile"], "dataset": campaign["dataset"],
        "percentile": "nearest-rank", "tiesBelowFraction": "0.05",
        "units": {"offeredRate": "arrivals/s", "correctCompletionsPerSecond": "completions/s", "p95NS": "ns",
                  "cpuMicrosecondsPerCorrectCompletion": "us/completion", "peakBytes": "B", "recoverySeconds": "s"},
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


def compute(holds, prices, determinate, passes):
    result = {"inputs": holds, "estimates": [], "unavailable": None}
    if determinate != BLOCKS or passes < 3:
        result["unavailable"] = "insufficient-determinate-passes"
    elif len(holds) != passes:
        result["unavailable"] = "incomplete-resource-coverage"
    elif not prices:
        result["unavailable"] = "price-snapshot-unavailable"
    else:
        maximum = {key: max(row[key] for row in holds) for key in ("busyCPUs", "peakBytes")}
        inputs = {key: describe([row[key] for row in holds]) for key in maximum}
        result.update(ranges=inputs, required=size(maximum))
        for provider in ("ec2", "digitalocean"):
            plans = [row for row in prices["rows"] if row["provider"] == provider]
            selected = price_plan(plans, result["required"])
            if selected is None:
                result["estimates"].append({"provider": provider, "unavailable": "no-fitting-plan"})
                continue
            cost, sku = selected
            per_hold_plans = [price_plan(plans, size(hold)) for hold in holds]
            result["estimates"].append({
                "provider": provider, "sku": sku, "monthlyUSD": exact(cost), "monthlyUSDNPlus1": exact(cost * 2),
                "displayMonthlyUSD": str(cost.quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
                "displayMonthlyUSDNPlus1": str((cost * 2).quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
                "plansByPassingHold": [{"attemptId": hold["attemptId"], "sku": per_hold[1] if per_hold else None}
                                       for hold, per_hold in zip(holds, per_hold_plans, strict=True)],
            })
    return result


def size(observed):
    cores = Decimal(str(observed["busyCPUs"])) / Decimal("0.70")
    gib = Decimal(observed["peakBytes"]) / (Decimal("0.80") * GIB)
    return {"vcpus": max(1, int(cores.to_integral_value(rounding=ROUND_CEILING))),
            "gib": int(gib.to_integral_value(rounding=ROUND_CEILING))}


def price_plan(plans, required):
    fits = []
    for row in plans:
        if row["vcpus"] >= required["vcpus"] and row["gib"] >= required["gib"]:
            cost = Decimal(row["usdPerHour"]) * MONTH
            if row["monthlyCapUSD"] is not None:
                cost = min(cost, Decimal(row["monthlyCapUSD"]))
            fits.append((cost, row["sku"]))
    return min(fits, default=None)


def validate_prices(prices):
    index_unique(prices["rows"], lambda row: (row["provider"], row["sku"]))
    require({row["provider"] for row in prices["rows"]} == {"ec2", "digitalocean"}, "price snapshot omits a provider")
    require(all((row["region"], row["monthlyCapUSD"] is None) ==
                (("us-east-2", True) if row["provider"] == "ec2" else ("nyc3", False)) for row in prices["rows"]),
            "price region or monthly cap differs from the pricing model")
