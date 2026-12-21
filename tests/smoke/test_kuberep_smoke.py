"""Phase A smoke test through KubeREP (~2 min): the smoke trace replayed by `kuberep.Lab` on the
`.kuberep/` recipe (12 KWOK nodes), checked like tests/integration/test_replay.py.

Needs docker, kwokctl and KubeREP in this venv (`uv pip install -e <path to kuberep>[datasets]`).
KubeREP creates and removes its own cluster; the `make cluster-up` testbed is not used.
"""

from __future__ import annotations

import json
import os
import subprocess

import pandas as pd
import pytest
import yaml

from pks.versions import REPO_ROOT
from pks.workload.generator import generate_trace
from pks.workload.kuberep_workload import write_workload
from pks.workload.spec import load_scenario

kuberep_lab = pytest.importorskip("kuberep.lab")
pytest.importorskip("pyarrow")
pytestmark = pytest.mark.integration

ENV = os.environ.get("PKS_KUBEREP_ENV", "pks-smoke")
SEEN: dict[str, list[str]] = {}  # facts read from the cluster while it exists


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    os.environ.setdefault("KUBEREP_PROJECT_DIR", str(REPO_ROOT / ".kuberep"))
    tmp = tmp_path_factory.mktemp("kuberep")
    trace = generate_trace(load_scenario(REPO_ROOT / "scenarios" / "smoke.yaml"), 3)
    wfile = write_workload(trace, tmp / "workload.json")
    with kuberep_lab.Lab("pks-phase-a", name=ENV, results_dir=tmp / "results") as lab:
        result = lab.run("homogeneous-batch", seed=3, workload_source="file", workload_file=str(wfile))
        scheduler = f"kwok-{lab.state.cluster_name}-kube-scheduler"
        inspect = subprocess.run(["docker", "inspect", scheduler, "--format", "{{json .Args}}"],
                                 capture_output=True, text=True, check=True)
    SEEN["scheduler_args"] = json.loads(inspect.stdout)
    return trace, result


def test_dataset_carries_the_trace_and_usage_ground_truth(run):
    trace, result = run
    d = result.directory / "dataset"
    jobs = pd.read_parquet(d / "jobs.parquet").set_index("job")
    df = trace.df.set_index("workload_id")
    assert set(jobs.index) == set(df.index)
    assert (jobs["source_regime"] == df.loc[jobs.index, "regime"]).all()  # hidden state, via source
    assert (jobs["cpu_profile"] == df.loc[jobs.index, "cpu_profile"]).all()
    usage = pd.read_parquet(d / "pod_usage.parquet")
    assert not usage.empty
    for _, u in usage.sample(min(len(usage), 50), random_state=0).iterrows():  # PKS's own model agrees
        cpu, mem = trace.usage_profiles(df.loc[u["job"]])
        assert abs(cpu.value_at(u["age_s"]) - u["cpu_usage_m"]) < 1e-3
        assert abs(mem.value_at(u["age_s"]) - u["mem_usage_mi"]) < 1e-3
    ns = pd.read_parquet(d / "node_state.parquet")
    per_node = usage.groupby(["t", "node"])["cpu_usage_m"].sum()
    joined = ns.set_index(["t", "node"])["cpu_usage_m"].loc[per_node.index]
    assert (abs(joined - per_node) < 1e-3).all()


def test_scheduler_client_limits_are_raised(run):
    # Same limits as infrastructure/kwok/scheduler-config.yaml (recipe: control_plane_args).
    assert {"--kube-api-qps=5000", "--kube-api-burst=10000"} <= set(SEEN["scheduler_args"])


def test_every_workload_completes_with_full_lifecycle(run):
    trace, result = run
    assert result.ok, result.error
    assert result.inputs["workload_provenance"]["trace_hash"] == trace.hash
    lc = pd.read_parquet(result.directory / "dataset" / "pod_lifecycle.parquet")
    counts = lc.groupby("event")["job"].nunique()
    for ev in ("created", "scheduled", "running", "finished"):
        assert counts[ev] == len(trace), ev


def test_replay_is_on_time(run):
    _, result = run
    lag = result.metric("submission_lag_s").value
    assert lag["p99"] < 0.25, lag


def test_running_time_matches_trace_duration(run):
    trace, result = run
    d = pd.read_parquet(result.directory / "dataset" / "scheduling_decisions.parquet")
    dur = trace.df.set_index("workload_id")["duration_s"]
    ran = (d["t_finished"] - d["t_running"]) - d["job"].map(dur)
    assert ran.abs().max() < 0.5, ran.describe()
    assert (d["pending_s"].dropna() >= 0).all()
    assert d["node"].notna().all() and d["virtual_node"].all()


def test_node_state_is_consistent(run):
    _, result = run
    ns = pd.read_parquet(result.directory / "dataset" / "node_state.parquet")
    assert ns["t"].nunique() >= 5
    assert (ns["cpu_requested_m"] <= ns["cpu_alloc_m"]).all(), "scheduler never overcommits requests"
    final = ns[ns["t"] == ns["t"].max()]
    assert final["pod_count"].sum() == 0  # everything finished


def test_bare_pods_carry_limits_and_usage(run):
    trace, result = run
    objs = yaml.safe_load((result.directory / "rendered-objects.yaml").read_text())["workload_objects"]
    assert len(objs) == len(trace) and {o["kind"] for o in objs} == {"Pod"}
    row = trace.df.iloc[0]
    pod = next(o for o in objs if o["metadata"]["labels"]["kuberep.dev/job"] == row["workload_id"])
    assert pod["metadata"]["annotations"]["usage.kuberep.dev/cpu-profile"] == row["cpu_profile"]
    limits = pod["spec"]["containers"][0]["resources"].get("limits", {})
    assert ("cpu" in limits) == (row["cpu_limit_m"] > 0)
