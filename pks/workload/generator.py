"""Seeded trace generation: ScenarioSpec + seed -> Trace (one row per workload).

Reproducibility rules:
- Independent random streams per concern (SeedSequence.spawn with fixed order), so changing e.g. the usage
  model leaves arrival times and requests untouched. Do not reorder STREAMS; append new ones at the end.
- Within a class, attributes are drawn in a fixed order for all of that class's workloads at once.
- Only rng.random() is consumed (inverse-CDF sampling), see pks.workload.distributions.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from pks.workload.distributions import correlated_uniforms
from pks.workload.spec import ResourceUsageSpec, ScenarioSpec, WorkloadClass
from pks.workload.trace import TRACE_COLUMNS, Trace

GENERATOR_VERSION = "1"
STREAMS = ("arrivals", "class_assignment", "requests", "durations", "usage")
PROFILE_KINDS = ("constant", "ramp", "square")


def _streams(seed: int) -> dict[str, np.random.Generator]:
    children = np.random.SeedSequence(seed).spawn(len(STREAMS))
    return {name: np.random.Generator(np.random.PCG64(ss)) for name, ss in zip(STREAMS, children, strict=True)}


def _usage_columns(
    prefix: str,
    spec: ResourceUsageSpec,
    request: np.ndarray,
    ratio_u: np.ndarray,
    duration_s: np.ndarray,
    rng: np.random.Generator,
) -> dict[str, np.ndarray]:
    n = len(request)
    level = request * spec.ratio.ppf(ratio_u)
    w = np.array([spec.profiles.constant, spec.profiles.ramp, spec.profiles.square], dtype=float)
    kind_idx = np.minimum(np.searchsorted(np.cumsum(w / w.sum()), rng.random(n), side="right"), 2)
    kinds = np.asarray(PROFILE_KINDS, dtype=object)[kind_idx]

    # Draw every parameter for every row (fixed consumption), then use the relevant ones per kind.
    start = spec.ramp_start_factor.sample(rng, n)
    ramp_len = np.maximum(1, np.round(spec.ramp_fraction.sample(rng, n) * duration_s))
    burst = spec.burst_factor.sample(rng, n)
    sq_period = np.maximum(1, np.round(spec.square_period_s.sample(rng, n)))
    sq_on = np.clip(np.round(spec.square_duty.sample(rng, n) * sq_period), 0, sq_period)

    base = level.copy()
    peak = np.zeros(n)
    period = np.ones(n)
    on = np.zeros(n)
    ramp = kinds == "ramp"
    base[ramp], peak[ramp], period[ramp] = level[ramp] * start[ramp], level[ramp], ramp_len[ramp]
    sq = kinds == "square"
    peak[sq], period[sq], on[sq] = level[sq] * burst[sq], sq_period[sq], sq_on[sq]
    return {
        f"{prefix}_profile": kinds,
        f"{prefix}_base": np.round(base, 3),
        f"{prefix}_peak": np.round(peak, 3),
        f"{prefix}_period_s": period.astype(np.int64),
        f"{prefix}_on_s": on.astype(np.int64),
    }


def _class_rows(c: WorkloadClass, n: int, rngs: dict[str, np.random.Generator]) -> dict[str, np.ndarray]:
    cpu_req = np.maximum(1, np.round(c.cpu_request_m.sample(rngs["requests"], n))).astype(np.int64)
    mem_req = np.maximum(1, np.round(c.mem_request_mi.sample(rngs["requests"], n))).astype(np.int64)
    duration = np.maximum(1.0, np.round(c.duration_s.sample(rngs["durations"], n), 3))
    u_cpu, u_mem = correlated_uniforms(rngs["usage"], n, c.usage_correlation)
    cols: dict[str, np.ndarray] = {
        "workload_class": np.full(n, c.name, dtype=object),
        "priority_class": np.full(n, c.priority_class or "", dtype=object),
        "cpu_request_m": cpu_req,
        "mem_request_mi": mem_req,
        "cpu_limit_m": _limit(cpu_req, c.cpu_limit_factor),
        "mem_limit_mi": _limit(mem_req, c.mem_limit_factor),
        "duration_s": duration,
    }
    cols.update(_usage_columns("cpu", c.cpu_usage, cpu_req.astype(float), u_cpu, duration, rngs["usage"]))
    cols.update(_usage_columns("mem", c.mem_usage, mem_req.astype(float), u_mem, duration, rngs["usage"]))
    return cols


def _limit(request: np.ndarray, factor: float | None) -> np.ndarray:
    if factor is None:
        return np.zeros(len(request), dtype=np.int64)  # 0 = no limit
    return np.ceil(request * factor).astype(np.int64)


def generate_trace(spec: ScenarioSpec, seed: int) -> Trace:
    rngs = _streams(seed)
    arrival_s, regime = spec.arrivals.sample(rngs["arrivals"], spec.horizon_s)
    n = len(arrival_s)

    weights = np.array([c.weight for c in spec.classes], dtype=float)
    cdf = np.cumsum(weights / weights.sum())
    class_idx = np.minimum(np.searchsorted(cdf, rngs["class_assignment"].random(n), side="right"), len(cdf) - 1)

    parts = []
    for k, c in enumerate(spec.classes):
        idx = np.flatnonzero(class_idx == k)
        parts.append(pd.DataFrame(_class_rows(c, len(idx), rngs), index=idx))
    attrs = pd.concat(parts).sort_index()

    df = pd.DataFrame(
        {
            "workload_id": [f"w{i:06d}" for i in range(n)],
            "arrival_s": np.round(arrival_s, 3),
            "regime": regime,
        }
    ).join(attrs)
    return Trace(df=df[list(TRACE_COLUMNS)], spec=spec, seed=seed, generator_version=GENERATOR_VERSION)
