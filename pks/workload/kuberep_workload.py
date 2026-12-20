"""Trace -> KubeREP workload file.

KubeREP owns the replay: it reads a BatchWorkload JSON file (KubeREP docs/workloads.md) and submits
one bare pod per row with requests, limits, a running time and the synthetic usage profiles, on KWOK
nodes. This module writes that file from a PKS trace. It needs no KubeREP import: the format is
plain JSON, and KubeREP validates it on load.

Mapping (one trace row -> one job, object "pod"):
  workload_id -> id; arrival_s, workload_class, duration_s as is (duration = running time)
  cpu_request_m / mem_request_mi -> cpu "<m>m" / memory "<mi>Mi"
  cpu_limit_m / mem_limit_mi -> cpu_limit / memory_limit (0 = no limit)
  priority_class -> priority_class (empty = none; the PriorityClass must exist in the cluster)
  cpu_* / mem_* profile columns -> usage.cpu (millicores) / usage.memory (MiB)
  regime -> source.regime (ground truth for analysis, not used by the replay)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

from pks.workload.trace import Trace

GENERATOR = "pks.workload"


def _profile(row: pd.Series, prefix: str) -> dict[str, Any]:
    return {
        "profile": str(row[f"{prefix}_profile"]),
        "base": float(row[f"{prefix}_base"]),
        "peak": float(row[f"{prefix}_peak"]),
        "period_s": int(row[f"{prefix}_period_s"]),
        "on_s": int(row[f"{prefix}_on_s"]),
    }


def job(row: pd.Series) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(row["workload_id"]),
        "arrival_s": float(row["arrival_s"]),
        "workload_class": str(row["workload_class"]),
        "object": "pod",
        "cpu": f"{int(row['cpu_request_m'])}m",
        "memory": f"{int(row['mem_request_mi'])}Mi",
        "duration_s": float(row["duration_s"]),
        "usage": {"cpu": _profile(row, "cpu"), "memory": _profile(row, "mem")},
        "source": {"regime": str(row["regime"])},
    }
    if int(row["cpu_limit_m"]) > 0:
        out["cpu_limit"] = f"{int(row['cpu_limit_m'])}m"
    if int(row["mem_limit_mi"]) > 0:
        out["memory_limit"] = f"{int(row['mem_limit_mi'])}Mi"
    if row["priority_class"]:
        out["priority_class"] = str(row["priority_class"])
    return out


def to_workload(trace: Trace) -> dict[str, Any]:
    """The trace as a KubeREP BatchWorkload document (kind trace-derived)."""
    return {
        "name": trace.spec.name,
        "kind": "trace-derived",
        "seed": trace.seed,
        "generator": GENERATOR,
        "parameters": {"generator_version": trace.generator_version},
        "jobs": [job(row) for _, row in trace.df.iterrows()],
        "provenance": {"trace_hash": trace.hash, "scenario": trace.spec.name},
    }


def write_workload(trace: Trace, path: Path) -> Path:
    path.write_text(json.dumps(to_workload(trace), indent=1) + "\n")
    return path
