"""Exact application compute estimates from retained reference evidence."""

from bisect import bisect_left
from fractions import Fraction
from math import ceil

from wb.campaign.protocol import BLOCKS

GIB = 2**30
WINDOW_NS = 30_000_000_000
CPU_TARGET = Fraction(7, 10)
MEMORY_TARGET = Fraction(4, 5)
MONTH_HOURS = 730


def ratio(value):
    return {"numerator": value.numerator, "denominator": value.denominator}


def peak_window(samples):
    """Pick the first maximum from windows ending at the first sample at or after 30 s."""
    offsets = [row["offsetNS"] for row in samples]
    best = None
    for index, left in enumerate(samples):
        end = bisect_left(offsets, left["offsetNS"] + WINDOW_NS, lo=index + 1)
        if end == len(samples):
            break
        right = samples[end]
        busy = Fraction((right["cpuUS"] - left["cpuUS"]) * 1000, right["offsetNS"] - left["offsetNS"])
        if best is None or busy > best[0]:
            best = busy, left["ordinal"], right["ordinal"]
    return best


def sizing_evidence(samples, start, finish):
    if start is None or finish is None:
        return None
    phase = [row for row in samples if start <= row["utcNS"] <= finish]
    previous = next((row for row in reversed(samples) if row["utcNS"] < start), None)
    if not previous or not phase:
        return None
    peak = max(row["peakBytes"] for row in phase)
    if peak <= previous["peakBytes"] and peak != max(row["currentBytes"] for row in phase):
        return None
    window = peak_window(phase)
    if window is None:
        return None
    busy, left, right = window
    return {"busyCPUs": ratio(busy), "peakBytes": peak, "window": [left, right]}


def busy_cpus(hold):
    value = hold["busyCPUs"]
    return Fraction(value["numerator"], value["denominator"])


def size(busy, peak):
    return {"vcpus": max(1, ceil(busy / CPU_TARGET)), "gib": ceil(peak / (MEMORY_TARGET * GIB))}


def usd(amount):
    """Format a terminating rational price as an exact decimal string."""
    scale = 100
    while scale % amount.denominator:
        scale *= 10
    digits = len(str(scale)) - 1
    whole, fraction = divmod(int(amount * scale), scale)
    return f"{whole}.{fraction:0{digits}d}"


def price_plan(plans, required):
    fits = []
    for row in plans:
        if row["vcpus"] >= required["vcpus"] and row["gib"] >= required["gib"]:
            cost = Fraction(row["usdPerHour"]) * MONTH_HOURS
            if row["provider"] == "digitalocean":
                cost = min(cost, Fraction(row["monthlyCapUSD"]))
            fits.append((cost, row["sku"]))
    return min(fits, default=None)


def compute(holds, prices, determinate, passes, *, skips=(), allocation="baseline"):
    result = {
        "inputs": holds, "estimates": [], "unavailable": None, "measuredAllocation": allocation,
        "passes": passes, "determinate": determinate, "monthHours": MONTH_HOURS,
        "cpuTarget": "0.70", "memoryTarget": "0.80",
    }
    if determinate != BLOCKS or passes < 3:
        result["unavailable"] = skips[0] if len(skips) == 1 and not determinate else "insufficient-determinate-passes"
    elif len(holds) != passes:
        result["unavailable"] = "incomplete-resource-coverage"
    else:
        cpus = [busy_cpus(row) for row in holds]
        peaks = [row["peakBytes"] for row in holds]
        result["ranges"] = {
            "busyCPUs": {"min": ratio(min(cpus)), "max": ratio(max(cpus))},
            "peakBytes": {"min": min(peaks), "max": max(peaks)},
        }
        result["required"] = size(max(cpus), max(peaks))
        if not prices:
            result["unavailable"] = "price-snapshot-unavailable"
            return result
        result["prices"] = {key: prices[key] for key in ("verifiedAt", "modelRevision")}
        for provider in ("ec2", "digitalocean"):
            plans = [row for row in prices["rows"] if row["provider"] == provider]
            selected = price_plan(plans, result["required"])
            if selected is None:
                result["estimates"].append({"provider": provider, "unavailable": "no-fitting-plan"})
                continue
            cost, sku = selected
            per_hold = [price_plan(plans, size(cpu, peak)) for cpu, peak in zip(cpus, peaks, strict=True)]
            skus = [plan[1] if plan else None for plan in per_hold]
            result["estimates"].append({
                "provider": provider, "sku": sku, "monthlyUSD": usd(cost), "monthlyUSDNPlus1": usd(cost * 2),
                "displayMonthlyUSD": str(int(cost + Fraction(1, 2))),
                "displayMonthlyUSDNPlus1": str(int(cost * 2 + Fraction(1, 2))),
                "planVariesByPassingHold": len(set(skus)) > 1,
                "plansByPassingHold": [{"attemptId": hold["attemptId"], "sku": plan}
                                       for hold, plan in zip(holds, skus, strict=True)],
            })
    return result
