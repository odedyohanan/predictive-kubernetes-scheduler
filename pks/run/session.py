"""One replay of a trace against the testbed: namespace -> record -> replay -> drain -> write -> clean up.

Outputs (results/runs/<run_id>/):
  submissions.parquet          planned vs actual submit time per pod (replayer accuracy)
  pod_lifecycle.parquet        first-seen lifecycle events per pod (observed_k8s)
  scheduling_failures.parquet  FailedScheduling events (observed_k8s)
  node_state.parquet           node allocatable vs requested over time (observed_k8s)
  scheduling_decisions.parquet one row per pod, derived from the above (derived)
  run.yaml                     run id, trace hash, wall-clock start, timings, completeness
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import yaml

from pks.run.clock import Clock, RealClock
from pks.run.kube import Kube, list_and_watch
from pks.run.recorder import FailedSchedulingLog, PodTracker
from pks.run.render import RUN_ID_LABEL, WORKLOAD_ID_LABEL, KwokPodRenderer
from pks.run.replayer import Replayer
from pks.run.sampler import NodeSampler
from pks.workload.trace import Trace


@dataclass
class ReplayResult:
    run_id: str
    directory: Path
    complete: bool
    pods_expected: int
    pods_terminal: int
    summary: dict


def decisions_frame(trace: Trace, lifecycle: pd.DataFrame, failures: pd.DataFrame, subs: pd.DataFrame) -> pd.DataFrame:
    """One row per workload: where it went and how long each phase took (source=derived)."""
    piv_local = lifecycle.pivot_table(index="workload_id", columns="event", values="t_local", aggfunc="first")
    piv_api = lifecycle.pivot_table(index="workload_id", columns="event", values="t_api", aggfunc="first")
    node = lifecycle[lifecycle["event"] == "scheduled"].groupby("workload_id")["node"].first()
    df = trace.df[
        ["workload_id", "workload_class", "arrival_s", "cpu_request_m", "mem_request_mi", "duration_s"]
    ].copy()
    df = df.merge(subs[["workload_id", "pod_name", "submit_s", "error"]], on="workload_id", how="left")
    df = df.set_index("workload_id")
    for ev in ("created", "scheduled", "running", "succeeded", "failed"):
        df[f"{ev}_t_local"] = piv_local[ev] if ev in piv_local else float("nan")
        df[f"{ev}_t_api"] = piv_api[ev] if ev in piv_api else float("nan")
    df["node"] = node
    # pending: creation -> scheduled. Local times (ms) measure it; API times (1 s) are kept for cross-checks.
    df["pending_s"] = df["scheduled_t_local"] - df["created_t_local"]
    df["pending_s_api"] = df["scheduled_t_api"] - df["created_t_api"]
    df["run_s_api"] = df["succeeded_t_api"] - df["running_t_api"]
    fs = failures.groupby("pod_name")["count"].sum() if not failures.empty else pd.Series(dtype=int)
    df["failed_scheduling_count"] = df["pod_name"].map(fs).fillna(0).astype(int)
    return df.reset_index()


class ReplaySession:
    def __init__(
        self,
        kube: Kube,
        trace: Trace,
        run_id: str,
        out_dir: Path,
        clock: Clock | None = None,
        sample_interval_s: float = 5.0,
        drain_grace_s: float = 300.0,
        log=print,
    ) -> None:
        self.kube = kube
        self.trace = trace
        self.run_id = run_id
        self.namespace = f"pks-run-{run_id}"
        self.out_dir = out_dir
        self.clock = clock or RealClock()
        self.sample_interval_s = sample_interval_s
        self.drain_grace_s = drain_grace_s
        self.log = log

    def drain_deadline_s(self) -> float:
        df = self.trace.df
        if df.empty:
            return 0.0
        return float((df["arrival_s"] + df["duration_s"]).max()) + self.drain_grace_s

    def run(self) -> ReplayResult:
        api = self.kube.api()
        if self.kube.namespace_exists(self.namespace):
            raise RuntimeError(f"namespace {self.namespace} already exists; choose another run id")
        self.kube.ensure_namespace(self.namespace, {RUN_ID_LABEL: self.run_id})

        start = self.clock.now()
        wall_start = self.clock.wall()
        tracker = PodTracker(self.clock, start, WORKLOAD_ID_LABEL)
        failures = FailedSchedulingLog(self.clock, start)
        stop = threading.Event()
        selector = f"{RUN_ID_LABEL}={self.run_id}"
        watchers = [
            threading.Thread(
                target=list_and_watch,
                args=(api.list_namespaced_pod, tracker.observe, stop),
                kwargs={"on_relist": tracker.relist, "namespace": self.namespace, "label_selector": selector},
                name="watch-pods",
                daemon=True,
            ),
            threading.Thread(
                target=list_and_watch,
                args=(api.list_namespaced_event, failures.observe, stop),
                kwargs={"on_relist": failures.relist, "namespace": self.namespace},
                name="watch-events",
                daemon=True,
            ),
        ]
        for w in watchers:
            w.start()
        sampler = NodeSampler(self.kube.list_nodes, tracker, self.clock, start, self.sample_interval_s)
        sampler.start_thread()

        renderer = KwokPodRenderer(self.trace, self.run_id, self.namespace)
        replayer = Replayer(self.kube.create_pod, self.clock)
        n = len(self.trace)
        self.log(f"[{self.run_id}] replaying {n} workloads over {self.trace.spec.horizon_s:.0f}s ...")
        try:
            subs = replayer.run(self.trace, renderer, start)
            self.log(f"[{self.run_id}] all submitted at t={self.clock.now() - start:.0f}s; draining ...")
            deadline = start + self.drain_deadline_s()
            last_report = 0.0
            while not tracker.all_terminal(n) and self.clock.now() < deadline:
                time.sleep(1.0)
                if self.clock.now() - last_report > 60:
                    last_report = self.clock.now()
                    done = sum(1 for s in tracker.snapshot() if s.terminal)
                    self.log(f"[{self.run_id}] t={self.clock.now() - start:.0f}s terminal {done}/{n}")
            sampler.sample_once()  # final state
        finally:
            replayer.stop()
            stop.set()
            sampler.stop()
            for w in watchers:
                w.join(timeout=70)
        end = self.clock.now()

        lifecycle = tracker.lifecycle_frame()
        fails = failures.frame()
        nodes = sampler.frame()
        decisions = decisions_frame(self.trace, lifecycle, fails, subs)
        terminal = int(decisions[["succeeded_t_local", "failed_t_local"]].notna().any(axis=1).sum())

        self.out_dir.mkdir(parents=True, exist_ok=True)
        subs.to_parquet(self.out_dir / "submissions.parquet", index=False)
        lifecycle.to_parquet(self.out_dir / "pod_lifecycle.parquet", index=False)
        fails.to_parquet(self.out_dir / "scheduling_failures.parquet", index=False)
        nodes.to_parquet(self.out_dir / "node_state.parquet", index=False)
        decisions.to_parquet(self.out_dir / "scheduling_decisions.parquet", index=False)
        summary = summarize(decisions, subs, nodes)
        meta = {
            "run_id": self.run_id,
            "namespace": self.namespace,
            "trace_hash": self.trace.hash,
            "scenario": self.trace.spec.name,
            "seed": self.trace.seed,
            "wall_start_epoch": round(wall_start, 3),
            "duration_s": round(end - start, 1),
            "pods_expected": n,
            "pods_terminal": terminal,
            "complete": terminal == n,
            "sampler_errors": sampler.errors,
            "summary": summary,
        }
        (self.out_dir / "run.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))

        self.kube.delete_namespace(self.namespace)
        self.log(f"[{self.run_id}] done: {terminal}/{n} terminal, results in {self.out_dir.name}/")
        return ReplayResult(self.run_id, self.out_dir, terminal == n, n, terminal, summary)


def summarize(decisions: pd.DataFrame, subs: pd.DataFrame, nodes: pd.DataFrame) -> dict:
    def q(s: pd.Series, p: float) -> float | None:
        s = s.dropna()
        return round(float(s.quantile(p)), 4) if len(s) else None

    util = None
    if not nodes.empty:
        per_t = nodes.groupby("t_local")[["cpu_requested_m", "cpu_alloc_m"]].sum()
        util = round(float((per_t["cpu_requested_m"] / per_t["cpu_alloc_m"]).max()), 4)
    return {
        "replay_lateness_ms_p50": q(subs["lateness_ms"], 0.5),
        "replay_lateness_ms_p99": q(subs["lateness_ms"], 0.99),
        "replay_lateness_ms_max": q(subs["lateness_ms"], 1.0),
        "create_errors": int((subs["error"] != "").sum()) if "error" in subs else 0,
        "pending_s_p50": q(decisions["pending_s"], 0.5),
        "pending_s_p95": q(decisions["pending_s"], 0.95),
        "pending_s_max": q(decisions["pending_s"], 1.0),
        "pods_with_failed_scheduling": int((decisions["failed_scheduling_count"] > 0).sum()),
        "peak_cluster_cpu_requested_fraction": util,
        "nodes_used": int(decisions["node"].nunique()),
    }
