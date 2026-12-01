"""Replayer, renderer, recorder state machine and node sampler, without a cluster."""

import threading

import pandas as pd
import pytest

from pks.annotations import DURATION
from pks.run.clock import FakeClock
from pks.run.recorder import FailedSchedulingLog, PodTracker, _quantity_m, _quantity_mi, pod_requests
from pks.run.render import RUN_ID_LABEL, WORKLOAD_ID_LABEL, KwokPodRenderer, validate_run_id
from pks.run.replayer import Replayer
from pks.run.sampler import node_rows
from pks.run.session import decisions_frame, summarize
from pks.versions import REPO_ROOT
from pks.workload.generator import generate_trace
from pks.workload.spec import load_scenario


@pytest.fixture(scope="module")
def trace():
    return generate_trace(load_scenario(REPO_ROOT / "scenarios" / "smoke.yaml"), 1)


# ---- renderer --------------------------------------------------------------------------------------
def test_render_pod(trace):
    row = trace.df.iloc[0]
    pod = KwokPodRenderer(trace, "run1", "ns1").render(row)
    assert pod["metadata"]["name"] == f"run1-{row['workload_id']}"
    assert pod["metadata"]["namespace"] == "ns1"
    assert pod["metadata"]["labels"][RUN_ID_LABEL] == "run1"
    assert pod["metadata"]["labels"][WORKLOAD_ID_LABEL] == row["workload_id"]
    assert pod["metadata"]["annotations"][DURATION] == f"{row['duration_s']:.3f}s"
    res = pod["spec"]["containers"][0]["resources"]
    assert res["requests"] == {"cpu": f"{row['cpu_request_m']}m", "memory": f"{row['mem_request_mi']}Mi"}
    assert "limits" not in res  # smoke scenario sets no limits
    assert pod["spec"]["schedulerName"] == "default-scheduler"
    assert "priorityClassName" not in pod["spec"]


@pytest.mark.parametrize("bad", ["Run", "a_b", "-x", "x" * 33, ""])
def test_run_id_validation(bad):
    with pytest.raises(ValueError):
        validate_run_id(bad)


# ---- replayer --------------------------------------------------------------------------------------
def test_replayer_submits_every_pod_at_planned_time(trace):
    clock = FakeClock()
    created = []
    replayer = Replayer(lambda ns, m: created.append((ns, m["metadata"]["name"])), clock, workers=1)
    start = clock.now()
    subs = replayer.run(trace, KwokPodRenderer(trace, "r", "ns"), start)
    assert len(subs) == len(trace) == len(created)
    assert list(subs["workload_id"]) == list(trace.df["workload_id"])
    assert (subs["lateness_ms"].abs() < 1e-6).all()  # fake clock: exactly on time
    assert (subs["error"] == "").all()


def test_replayer_records_create_errors_and_continues(trace):
    clock = FakeClock()

    def flaky(ns, manifest):
        if manifest["metadata"]["name"].endswith("w000001"):
            raise RuntimeError("boom")

    subs = Replayer(flaky, clock, workers=1).run(trace, KwokPodRenderer(trace, "r", "ns"), clock.now())
    assert len(subs) == len(trace)
    assert subs.loc[subs["workload_id"] == "w000001", "error"].item().startswith("RuntimeError: boom")
    assert (subs["error"] != "").sum() == 1


def test_replayer_stop():
    class Blocking(FakeClock):
        def sleep_until(self, t, stop=None):
            return False  # behaves as if stop was requested before the first arrival

    trace = generate_trace(load_scenario(REPO_ROOT / "scenarios" / "smoke.yaml"), 1)
    subs = Replayer(lambda ns, m: None, Blocking()).run(trace, KwokPodRenderer(trace, "r", "ns"), 0.0)
    assert subs.empty


# ---- recorder --------------------------------------------------------------------------------------
def pod(name, phase="Pending", node=None, sched_time=None, start_time=None, finished=None, wid="w000000"):
    p = {
        "metadata": {
            "name": name,
            "creationTimestamp": "2026-01-01T00:00:00Z",
            "labels": {WORKLOAD_ID_LABEL: wid},
        },
        "spec": {"containers": [{"name": "c", "resources": {"requests": {"cpu": "250m", "memory": "1Gi"}}}]},
        "status": {"phase": phase, "conditions": []},
    }
    if node:
        p["spec"]["nodeName"] = node
        p["status"]["conditions"].append(
            {"type": "PodScheduled", "status": "True", "lastTransitionTime": sched_time or "2026-01-01T00:00:01Z"}
        )
    if start_time:
        p["status"]["startTime"] = start_time
    if finished:
        p["status"]["containerStatuses"] = [{"state": {"terminated": {"finishedAt": finished, "reason": "Completed"}}}]
    return p


def test_tracker_emits_each_transition_once_in_order():
    clock = FakeClock()
    t = PodTracker(clock, clock.now(), WORKLOAD_ID_LABEL)
    t.observe("ADDED", pod("p"))
    clock.advance(0.5)
    t.observe("MODIFIED", pod("p", node="n1"))
    t.observe("MODIFIED", pod("p", node="n1"))  # duplicate update: no new event
    clock.advance(0.1)
    t.observe("MODIFIED", pod("p", "Running", "n1", start_time="2026-01-01T00:00:01Z"))
    clock.advance(10)
    t.observe(
        "MODIFIED", pod("p", "Succeeded", "n1", start_time="2026-01-01T00:00:01Z", finished="2026-01-01T00:00:11Z")
    )
    t.observe("DELETED", pod("p", "Succeeded", "n1", finished="2026-01-01T00:00:11Z"))
    df = t.lifecycle_frame()
    assert list(df["event"]) == ["created", "scheduled", "running", "succeeded", "deleted"]
    assert list(df["t_local"]) == pytest.approx([0, 0.5, 0.6, 10.6, 10.6])
    assert df.loc[df["event"] == "scheduled", "node"].item() == "n1"
    assert df.loc[df["event"] == "succeeded", "t_api"].item() - df.loc[df["event"] == "running", "t_api"].item() == 10
    assert df.loc[df["event"] == "succeeded", "reason"].item() == "Completed"
    assert t.all_terminal(1)


def test_tracker_handles_missed_intermediate_states():
    """A watch gap may skip states; the first observation already Succeeded still yields all events."""
    clock = FakeClock()
    t = PodTracker(clock, clock.now(), WORKLOAD_ID_LABEL)
    t.observe("ADDED", pod("p", "Succeeded", "n1", start_time="2026-01-01T00:00:01Z", finished="2026-01-01T00:00:05Z"))
    assert list(t.lifecycle_frame()["event"]) == ["created", "scheduled", "running", "succeeded"]


def test_relist_detects_pods_deleted_while_not_watching():
    clock = FakeClock()
    t = PodTracker(clock, clock.now(), WORKLOAD_ID_LABEL)
    t.observe("ADDED", pod("a"))
    t.observe("ADDED", pod("b", wid="w000001"))
    t.relist([pod("a")])
    df = t.lifecycle_frame()
    assert df[(df.pod_name == "b") & (df.event == "deleted")].shape[0] == 1
    assert df[(df.pod_name == "a") & (df.event == "deleted")].empty


def test_tracker_is_thread_safe():
    clock = FakeClock()
    t = PodTracker(clock, clock.now(), WORKLOAD_ID_LABEL)

    def feed(k):
        for i in range(200):
            t.observe("ADDED", pod(f"p{k}-{i}", wid=f"w{k}{i}"))

    threads = [threading.Thread(target=feed, args=(k,)) for k in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(t.lifecycle_frame()) == 800


@pytest.mark.parametrize(("q", "m"), [("250m", 250), ("1", 1000), ("1.5", 1500), ("0", 0)])
def test_cpu_quantity(q, m):
    assert _quantity_m(q) == m


@pytest.mark.parametrize(("q", "mi"), [("1Gi", 1024), ("512Mi", 512), ("1048576Ki", 1024), ("1073741824", 1024)])
def test_mem_quantity(q, mi):
    assert _quantity_mi(q) == mi


def test_pod_requests_sums_containers():
    p = {"spec": {"containers": [{"resources": {"requests": {"cpu": "250m", "memory": "1Gi"}}}, {"resources": {}}]}}
    assert pod_requests(p) == (250, 1024)


def test_failed_scheduling_log_keeps_latest_count():
    clock = FakeClock()
    log = FailedSchedulingLog(clock, clock.now())
    ev = {
        "reason": "FailedScheduling",
        "involvedObject": {"name": "p"},
        "metadata": {"uid": "u1"},
        "message": "0/12 nodes are available: 12 Insufficient cpu.",
        "count": 1,
    }
    log.observe("ADDED", ev)
    clock.advance(3)
    log.observe("MODIFIED", {**ev, "count": 4})
    log.observe("ADDED", {**ev, "reason": "Scheduled"})  # ignored
    f = log.frame()
    assert len(f) == 1 and f["count"].item() == 4
    assert f["last_t_local"].item() - f["first_t_local"].item() == pytest.approx(3)


# ---- sampler ---------------------------------------------------------------------------------------
def test_node_rows_count_only_bound_non_terminal_pods():
    clock = FakeClock()
    t = PodTracker(clock, clock.now(), WORKLOAD_ID_LABEL)
    t.observe("ADDED", pod("running", "Running", "n1", wid="w1"))
    t.observe("ADDED", pod("pending", wid="w2"))
    t.observe("ADDED", pod("done", "Succeeded", "n1", finished="2026-01-01T00:00:05Z", wid="w3"))
    nodes = [
        {
            "metadata": {"name": "n1"},
            "status": {
                "allocatable": {"cpu": "4", "memory": "16Gi"},
                "conditions": [{"type": "Ready", "status": "True"}],
            },
        },
        {"metadata": {"name": "n2"}, "status": {"allocatable": {"cpu": "8", "memory": "32Gi"}, "conditions": []}},
    ]
    rows = {r["node"]: r for r in node_rows(1.0, nodes, t)}
    assert rows["n1"]["cpu_requested_m"] == 250 and rows["n1"]["pod_count"] == 1
    assert rows["n1"]["cpu_alloc_m"] == 4000 and rows["n1"]["mem_alloc_mi"] == 16384 and rows["n1"]["ready"]
    assert rows["n2"]["pod_count"] == 0 and not rows["n2"]["ready"]


# ---- derived decisions -----------------------------------------------------------------------------
def test_decisions_frame_and_summary(trace):
    small = trace.df.head(2)
    sub_trace = type(trace)(df=small, spec=trace.spec, seed=1, generator_version="1")
    subs = pd.DataFrame(
        {
            "workload_id": small["workload_id"],
            "pod_name": ["r-" + w for w in small["workload_id"]],
            "submit_s": [1.0, 2.0],
            "error": ["", ""],
            "lateness_ms": [3.0, 5.0],
        }
    )
    w0, w1 = small["workload_id"]
    lc = pd.DataFrame(
        [
            (w0, "created", 100.0, 1.01, ""),
            (w0, "scheduled", 101.0, 1.02, "n1"),
            (w0, "running", 101.0, 1.03, "n1"),
            (w0, "succeeded", 111.0, 11.03, "n1"),
            (w1, "created", 102.0, 2.01, ""),
        ],
        columns=["workload_id", "event", "t_api", "t_local", "node"],
    )
    fails = pd.DataFrame({"pod_name": ["r-" + w1], "count": [3]})
    d = decisions_frame(sub_trace, lc, fails, subs).set_index("workload_id")
    assert d.loc[w0, "node"] == "n1"
    assert d.loc[w0, "pending_s"] == pytest.approx(0.01)
    assert d.loc[w0, "run_s_api"] == 10
    assert pd.isna(d.loc[w1, "scheduled_t_local"])
    assert d.loc[w1, "failed_scheduling_count"] == 3
    s = summarize(d.reset_index(), subs, pd.DataFrame())
    assert s["pods_with_failed_scheduling"] == 1 and s["nodes_used"] == 1
