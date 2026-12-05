"""Campaign scheduling and validity rules over recorded evidence."""

from dataclasses import asdict, dataclass
from typing import Literal

from wb.benchmark.schedule import rng

VERSION = 1
CLASSIFIER_VERSION = 1
BLOCKS = 5
PROBE_SECONDS = 30
SEARCH_SECONDS = 900
MAX_PROBES = 12
PASS = "pass"
FAIL = "entry-failure"
INVALID = "invalid"
INTERRUPTED = "interrupted"
LIMITS = {"generator-limited", "stock-limited", "database-limited", "redis-limited", "storage-limited",
          "unresolved"}


@dataclass(frozen=True)
class Classification:
    attribution: str
    observed: Literal["pass", "fail", "incomplete"]
    reasons: tuple[str, ...] = ()
    determinate: bool = False
    lower_bound: bool = False
    upper_bound: bool = False
    foreground_medians: bool = False
    resource_medians: bool = False
    memory_peak: bool = False
    recovery: bool = False

    def record(self):
        return {"classifierVersion": CLASSIFIER_VERSION, **asdict(self)}


def classify(*, interrupted=False, invalid=(), foreground=False, queue=False, drops=False,
             generator=(), supporting=(), ceiling=None, independent_entry_failure=False, overload=False, peak_established=True):
    """Keep the observed gates, bound attribution and metric eligibility independent."""
    if interrupted:
        return Classification(INTERRUPTED, "incomplete", ("executor_interrupted",))
    if invalid:
        return Classification(INVALID, "incomplete", tuple(invalid))
    passed = foreground and queue and not drops and not independent_entry_failure
    observed = "pass" if passed else "fail"
    if generator:
        return Classification("generator-limited" if not supporting else "unresolved", observed,
                              tuple(generator) + tuple(supporting))
    if supporting:
        return Classification(supporting[0] if len(supporting) == 1 else "unresolved", observed, tuple(supporting))
    if drops and not independent_entry_failure:
        return Classification("unresolved", observed, ("drops_without_independent_entry_failure",))
    if passed:
        return Classification(ceiling or PASS, observed, (ceiling,) if ceiling else (),
                              determinate=True, lower_bound=not overload, foreground_medians=not overload,
                              resource_medians=not overload, memory_peak=not overload and peak_established, recovery=overload)
    reasons = tuple(reason for failed, reason in (
        (not foreground, "foreground_objective"), (not queue, "queue_objective"),
        (drops, "dropped_arrivals"), (independent_entry_failure, "application_exit"),
    ) if failed)
    return Classification(FAIL, observed, reasons, determinate=True, upper_bound=not overload,
                          recovery=overload and not independent_entry_failure and not drops)


@dataclass(frozen=True)
class Probe:
    rate: int
    # None denotes an indeterminate probe, including a supporting-service limit.
    passed: bool | None


def high_reference_rate(pilot_lowest):
    """Return 80% of the pilot rate, rounded down to ten arrivals/s (both in tenths)."""
    return (pilot_lowest or 0) * 8 // 1000 * 100


def next_probe(ceiling, probes, elapsed, *, seed_rate=500):
    if len(probes) >= MAX_PROBES or elapsed + PROBE_SECONDS > SEARCH_SECONDS:
        return None
    evidence = {probe.rate: probe.passed for probe in probes}
    if not evidence:
        return min(seed_rate, ceiling)
    last = probes[-1]
    if last.passed is None:
        return None
    good, bad = exploration_bounds(probes)
    if good == ceiling:
        candidate = max(10, ceiling // 2)
        return candidate if all(probe.rate == ceiling for probe in probes) and candidate != ceiling else None
    if good is not None and bad is not None:
        if bad - good <= 1 or (bad - good) * 20 <= good:
            return None
        candidate = (good + bad) // 2
    elif good is not None:
        candidate = min(good * 2, ceiling)
    else:
        candidate = max(last.rate // 2, 10)
    return None if candidate in evidence else candidate


def exploration_bounds(probes):
    good = max((probe.rate for probe in probes if probe.passed is True), default=None)
    bad = min((probe.rate for probe in probes if probe.passed is False and
               (good is None or probe.rate > good)), default=None)
    return good, bad


def candidates(ceiling, probes):
    good, bad = exploration_bounds(probes)
    if good is None:
        # Confirm the lowest measured failure as possible upper-bound evidence.
        return (bad,) if bad is not None else ()
    if good == ceiling:
        prior = max((probe.rate for probe in probes if probe.rate < good and probe.passed is not None), default=None)
        return (prior, good) if prior is not None else (good,)
    # If the budget expired on an open search, confirm the next doubled
    # candidate within the proven planning ceiling.
    return (good, bad if bad is not None else min(good * 2, ceiling))


def confirmation(by_rate):
    """Return the confirmed bracket, retaining incomplete rates and their pass counts."""
    rates = {}
    for rate, outcomes in sorted(by_rate.items()):
        determinate = [outcome for outcome in outcomes if outcome["determinate"]]
        passes = sum(outcome["observed"] == PASS for outcome in determinate)
        rates[rate] = {"determinate": len(determinate), "passes": passes,
                       "status": ("pass" if passes >= 3 else "fail") if len(determinate) == BLOCKS else "incomplete"}
    lower = max((rate for rate, result in rates.items() if result["status"] == PASS), default=None)
    upper = min((rate for rate, result in rates.items() if result["status"] == "fail"
                 and (lower is None or rate > lower)), default=None)
    upper_reason = None
    if upper is None:
        limits = sorted({outcome["attribution"] for outcomes in by_rate.values() for outcome in outcomes
                         if outcome["attribution"] in LIMITS})
        upper_reason = limits or ["no-confirmed-higher-failure"]
    return {"lower": lower, "upper": upper, "width": upper - lower if lower is not None and upper else None,
            "upperOpenReasons": upper_reason, "rates": rates}


def block_seed(seed, block):
    return rng(seed, "block", block).getrandbits(64)


def shuffled(seed, label, items):
    items = list(items)
    rng(seed, label).shuffle(items)
    return items


def replacement_allowed(attempts):
    return len(attempts) == 1 and attempts[0] in (INVALID, INTERRUPTED)
