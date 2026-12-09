"""Pure registration, staged planning and selection for the equal tuning sweep."""

from dataclasses import dataclass, field
from fractions import Fraction
import json

STAGES = {"web": 3, "database": 3, "workers": 3, "interactions": 2}
VERSION = 3
FINAL_REPEATS = 2
MAX_STEP_DOWN_RATES = 3
RATE_FLOOR = 10  # One arrival per second.
DEFAULT_SEED_RATE = 500  # Rates are in tenths of an arrival per second.
SHORT_WARMUP_SECONDS = 20
CONFIRMATION_WARMUP_SECONDS = 60
HOLD_SECONDS = 180

# Enterprise revision 2 baseline probes in docs/pilot/2026-12-04-part-2.md,
# with Laravel Go superseded by the re-search in 2026-12-05-part-3.md.
PILOT_BASELINE_RATES = {
    "axum/tokio": 1000,
    "django/gunicorn": 2000,
    "fastapi/uvicorn": 250,
    "gin/net-http": 500,
    "go/net-http": 500,
    "laravel-go/net-http": 1000,
    "laravel-rust/tokio": 5000,
    "laravel/octane-frankenphp": 343,
    "laravel/php-fpm": 359,
    "loco/tokio": 4000,
    "symfony/frankenphp-worker": 2000,
    "symfony/php-fpm": 2000,
}


def baseline_seed_rate(entry, allocation, dataset):
    if allocation == "baseline" and (dataset["scale"], dataset["revision"]) == ("enterprise", 2):
        return PILOT_BASELINE_RATES.get(entry, DEFAULT_SEED_RATE)
    return DEFAULT_SEED_RATE


def baseline(registration):
    return {key: knob["baseline"] for key, knob in registration["knobs"].items()}


def setting_key(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def registered_value(knob, value):
    return setting_key(value) in {setting_key(choice) for choice in (knob["baseline"], *knob["candidates"])}


def registration_errors(registration, runtime_keys, preparation_keys, fixed_keys):
    knobs = registration["knobs"]
    for key in sorted(knobs.keys() & fixed_keys):
        yield f"knob {key!r} shadows a fixed setting"
    if "stages" not in registration:
        return
    used = set()
    for stage in STAGES:
        for candidate in registration["stages"].get(stage, ()):
            if stage != "interactions" and len(candidate) != 1:
                yield f"{stage} candidates must change one knob"
            for key, value in candidate.items():
                used.add(key)
                if key not in knobs:
                    yield f"{stage} references undeclared knob {key!r}"
                elif not registered_value(knobs[key], value):
                    yield f"{stage} uses an unregistered value for {key!r}"
    for key in sorted(used - runtime_keys):
        yield f"staged knob {key!r} must bind to a web or worker setting"
    for key in sorted(used & preparation_keys):
        yield f"staged knob {key!r} cannot change snapshot preparation or queue inspection"


def plan_stage(registration, stage, carried, seen):
    """Apply pre-registered overrides in order, measuring each configuration once."""
    planned = []
    known = {setting_key(values) for values in seen}
    overrides = [{}] if stage == "baseline" else registration["stages"].get(stage, ())
    for override in overrides:
        values = carried | override
        key = setting_key(values)
        if key not in known:
            known.add(key)
            planned.append(values)
    return planned


@dataclass(frozen=True)
class Capacity:
    rate: int | None
    limits: tuple[str, ...] = ()
    external_limits: dict[int, tuple[str, ...]] = field(default_factory=dict)
    first_failure: int | None = None

    def record(self):
        return {"rate": self.rate, "limits": self.limits}


@dataclass(frozen=True)
class Resources:
    cpu_per_completion: Fraction | None
    peak_bytes: int | None


def within_five_percent(value, best):
    return value == best or abs(value - best) * 20 < best


def contenders(capacities):
    """Return the contenders and why each qualifies for a common rate."""
    eligible = {key: result for key, result in capacities.items() if result.rate is not None}
    if not eligible:
        return {}
    best = max(result.rate for result in eligible.values())
    tied = {}
    for key, result in eligible.items():
        if within_five_percent(result.rate, best):
            tied[key] = {"reason": "within-five-percent"}
        elif result.first_failure is None or result.first_failure > best:
            blocked = min((rate for rate in result.external_limits if result.rate < rate <= best), default=None)
            if blocked is not None:
                tied[key] = {"reason": "external-limit", "rate": blocked, "limits": result.external_limits[blocked]}
    return tied


def select(tied, common=None):
    """Select from the throughput contenders using valid common-rate resources."""
    if len(tied) < 2:
        return next(iter(tied), None)
    if common is None or common.keys() != set(tied):
        raise ValueError("selection requires evidence at a common valid rate")
    for field in ("cpu_per_completion", "peak_bytes"):
        metrics = {key: getattr(common[key], field) for key in tied}
        # Only compare a metric if every remaining configuration supplies it.
        if all(value is not None for value in metrics.values()):
            best = min(metrics.values())
            tied = tuple(key for key in tied if within_five_percent(metrics[key], best))
    # Baseline is registered first. Equally ranked non-baseline configurations
    # follow their staged registration order.
    return min(tied)
