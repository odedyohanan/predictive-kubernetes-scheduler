"""Phase A step 5 acceptance test: replay a short trace end to end and check the recorded data (~2 min)."""

from __future__ import annotations

import time

import pandas as pd
import pytest
import yaml

from pks.run.kube import Kube
from pks.run.session import ReplaySession
from pks.versions import REPO_ROOT
from pks.workload.generator import generate_trace
from pks.workload.spec import load_scenario

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def replay(testbed, tmp_path_factory):
    trace = generate_trace(load_scenario(REPO_ROOT / "scenarios" / "smoke.yaml"), 3)
    run_id = f"it-{time.strftime('%H%M%S')}"
    out = tmp_path_factory.mktemp("run") / run_id
    result = ReplaySession(
        Kube(testbed.kubeconfig_path()), trace, run_id, out, drain_grace_s=90, log=lambda *_: None
    ).run()
    return trace, result


def test_every_workload_completes_with_full_lifecycle(replay):
    trace, result = replay
    assert result.complete, result
    lc = pd.read_parquet(result.directory / "pod_lifecycle.parquet")
    counts = lc.groupby("event")["workload_id"].nunique()
    for ev in ("created", "scheduled", "running", "succeeded"):
        assert counts[ev] == len(trace), ev


def test_replay_is_on_time(replay):
    _, result = replay
    subs = pd.read_parquet(result.directory / "submissions.parquet")
    assert (subs["error"] == "").all()
    assert subs["lateness_ms"].quantile(0.99) < 250


def test_running_time_matches_trace_duration(replay):
    _, result = replay
    d = pd.read_parquet(result.directory / "scheduling_decisions.parquet")
    local = d["succeeded_t_local"] - d["running_t_local"] - d["duration_s"]
    # local observation adds watch latency (ms); API timestamps have 1 s resolution
    assert local.abs().max() < 0.5
    assert (d["run_s_api"] - d["duration_s"]).abs().max() <= 1.5
    assert (d["pending_s"] >= 0).all()
    assert d["node"].notna().all()


def test_node_state_is_consistent_with_decisions(replay):
    _, result = replay
    ns = pd.read_parquet(result.directory / "node_state.parquet")
    assert ns["t_local"].nunique() >= 5
    assert (ns["cpu_requested_m"] <= ns["cpu_alloc_m"]).all(), "scheduler never overcommits requests"
    final = ns[ns["t_local"] == ns["t_local"].max()]
    assert final["pod_count"].sum() == 0  # everything finished


def test_run_metadata(replay):
    trace, result = replay
    meta = yaml.safe_load((result.directory / "run.yaml").read_text())
    assert meta["trace_hash"] == trace.hash and meta["complete"] is True
    assert meta["wall_start_epoch"] > 1.7e9
