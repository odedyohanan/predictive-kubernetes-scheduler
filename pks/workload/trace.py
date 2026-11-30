"""A workload trace: the persisted, replayable input of an experiment.

Files (in one directory):
  trace.parquet  one row per workload (schema: TRACE_COLUMNS)
  trace.yaml     human-readable metadata: scenario spec, seed, generator version, row count, content hash

The content hash is computed from a canonical text rendering of the rows (not from Parquet bytes, which
depend on the pyarrow version), so the same trace always has the same hash.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from pks.annotations import DURATION
from pks.workload.spec import ScenarioSpec
from pks.workload.usage import UsageProfile

# name -> (dtype, meaning). Usage columns: CPU in millicores, memory in MiB (see pks.workload.usage).
TRACE_SCHEMA: dict[str, tuple[str, str]] = {
    "workload_id": ("str", "unique id within the trace, w000000 ..."),
    "arrival_s": ("float", "submission time in trace seconds from experiment start"),
    "regime": ("str", "hidden state of the arrival process (ground truth for analysis only)"),
    "workload_class": ("str", "workload class name from the scenario"),
    "priority_class": ("str", "PriorityClass name, empty = none"),
    "cpu_request_m": ("int", "CPU request, millicores (what the scheduler sees)"),
    "mem_request_mi": ("int", "memory request, MiB (what the scheduler sees)"),
    "cpu_limit_m": ("int", "CPU limit, millicores; 0 = no limit"),
    "mem_limit_mi": ("int", "memory limit, MiB; 0 = no limit"),
    "duration_s": ("float", "running time once started (KWOK pod-complete-trace stage)"),
    "cpu_profile": ("str", "synthetic CPU usage profile: constant | ramp | square"),
    "cpu_base": ("float", "profile base level, millicores"),
    "cpu_peak": ("float", "profile peak level, millicores (ramp end / square on-level)"),
    "cpu_period_s": ("int", "ramp length or square cycle, seconds"),
    "cpu_on_s": ("int", "square: seconds on per cycle"),
    "mem_profile": ("str", "synthetic memory usage profile"),
    "mem_base": ("float", "profile base level, MiB"),
    "mem_peak": ("float", "profile peak level, MiB"),
    "mem_period_s": ("int", "ramp length or square cycle, seconds"),
    "mem_on_s": ("int", "square: seconds on per cycle"),
}
TRACE_COLUMNS = tuple(TRACE_SCHEMA)


def content_hash(df: pd.DataFrame) -> str:
    canonical = df[list(TRACE_COLUMNS)].to_csv(index=False, float_format="%.6f", lineterminator="\n")
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


@dataclass
class Trace:
    df: pd.DataFrame
    spec: ScenarioSpec
    seed: int
    generator_version: str

    @property
    def hash(self) -> str:
        return content_hash(self.df)

    def __len__(self) -> int:
        return len(self.df)

    def metadata(self) -> dict:
        return {
            "trace_hash": self.hash,
            "rows": len(self),
            "seed": self.seed,
            "generator_version": self.generator_version,
            "scenario": self.spec.model_dump(mode="json"),
        }

    def save(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        self.df.to_parquet(directory / "trace.parquet", index=False)
        (directory / "trace.yaml").write_text(yaml.safe_dump(self.metadata(), sort_keys=False))
        return directory

    @classmethod
    def load(cls, directory: Path, verify: bool = True) -> Trace:
        meta = yaml.safe_load((directory / "trace.yaml").read_text())
        df = pd.read_parquet(directory / "trace.parquet")
        trace = cls(
            df=df,
            spec=ScenarioSpec.model_validate(meta["scenario"]),
            seed=meta["seed"],
            generator_version=meta["generator_version"],
        )
        if verify and trace.hash != meta["trace_hash"]:
            raise ValueError(f"trace hash mismatch in {directory.name}: file content changed")
        return trace

    # ---- views used by the replayer and by analysis -----------------------------------------------
    def usage_profiles(self, row: pd.Series) -> tuple[UsageProfile, UsageProfile]:
        def profile(prefix: str) -> UsageProfile:
            return UsageProfile(
                kind=row[f"{prefix}_profile"],
                base=float(row[f"{prefix}_base"]),
                peak=float(row[f"{prefix}_peak"]),
                period_s=int(row[f"{prefix}_period_s"]),
                on_s=int(row[f"{prefix}_on_s"]),
            )

        return profile("cpu"), profile("mem")

    def annotations(self, row: pd.Series) -> dict[str, str]:
        """KWOK annotations for one workload. Trace seconds are wall-clock seconds (no time compression)."""
        cpu, mem = self.usage_profiles(row)
        return {
            DURATION: f"{float(row['duration_s']):.3f}s",
            **cpu.annotations("cpu"),
            **mem.annotations("mem"),
        }

    def summary(self) -> dict:
        df = self.df
        if df.empty:
            return {"rows": 0}
        horizon = self.spec.horizon_s
        return {
            "rows": len(df),
            "arrival_rate_per_s": round(len(df) / horizon, 4),
            "mean_duration_s": round(float(df["duration_s"].mean()), 2),
            "mean_cpu_request_m": round(float(df["cpu_request_m"].mean()), 1),
            "mean_mem_request_mi": round(float(df["mem_request_mi"].mean()), 1),
            # Little's law estimate of steady-state concurrently requested resources
            "littles_law_cpu_requested_cores": round(
                float((df["cpu_request_m"] * df["duration_s"]).sum() / horizon / 1000), 2
            ),
            "littles_law_mem_requested_gi": round(
                float((df["mem_request_mi"] * df["duration_s"]).sum() / horizon / 1024), 2
            ),
            # usage level: the ramp's end level, otherwise the base level (square bursts go above it)
            "cpu_level_to_request_median": round(
                float(
                    np.median(
                        np.where(df["cpu_profile"] == "ramp", df["cpu_peak"], df["cpu_base"]) / df["cpu_request_m"]
                    )
                ),
                3,
            ),
            "classes": df["workload_class"].value_counts().to_dict(),
            "regimes": df["regime"].value_counts().to_dict(),
            "cpu_profiles": df["cpu_profile"].value_counts().to_dict(),
        }
