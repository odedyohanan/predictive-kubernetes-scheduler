"""Phase A step 2 acceptance tests: the KWOK testbed behaves as the experiment layer assumes.

Run with: make cluster-up && make test-integration
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest

from pks.annotations import DURATION
from pks.workload.usage import UsageProfile

from .conftest import get_json, metric_value, parse_time, scrape, wait_for, wait_for_pod_metric

pytestmark = pytest.mark.integration


def test_nodes_match_topology(kc, topology):
    nodes = {n["metadata"]["name"]: n for n in get_json(kc, "nodes")["items"]}
    assert set(nodes) == set(topology.node_names())
    for g in topology.groups:
        for name in (n for n in nodes if n.startswith(g.name + "-")):
            st = nodes[name]["status"]
            assert st["allocatable"]["cpu"] == g.cpu
            assert st["allocatable"]["memory"] == g.memory
            ready = next(c for c in st["conditions"] if c["type"] == "Ready")
            assert ready["status"] == "True"


def test_default_scheduler_places_pod_and_trace_duration_is_exact(kc, create_pod, namespace):
    duration_s = 12
    create_pod("dur", {DURATION: f"{duration_s}s"})

    def succeeded():
        p = get_json(kc, "pod", "dur", "-n", namespace)
        return p if p["status"].get("phase") == "Succeeded" else None

    pod = wait_for(succeeded, timeout_s=duration_s + 20, what="pod Succeeded")
    assert pod["spec"]["nodeName"]
    scheduled = next(c for c in pod["status"]["conditions"] if c["type"] == "PodScheduled")
    assert scheduled["status"] == "True"

    term = pod["status"]["containerStatuses"][0]["state"]["terminated"]
    running_s = (parse_time(term["finishedAt"]) - parse_time(term["startedAt"])).total_seconds()
    # API timestamps have 1 s resolution.
    assert abs(running_s - duration_s) <= 1.5, running_s

    events = kc("get", "events", "-n", namespace, "--field-selector", "involvedObject.name=dur,reason=Scheduled")
    assert "Successfully assigned" in events


def test_pod_without_duration_keeps_running(kc, create_pod, namespace):
    create_pod("forever", {})
    wait_for(lambda: get_json(kc, "pod", "forever", "-n", namespace)["status"].get("phase") == "Running", 20)
    time.sleep(5)
    assert get_json(kc, "pod", "forever", "-n", namespace)["status"]["phase"] == "Running"


def _pod_age_s(kc, namespace, name) -> float:
    created = parse_time(get_json(kc, "pod", name, "-n", namespace)["metadata"]["creationTimestamp"])
    return (datetime.now(UTC) - created).total_seconds()


def test_constant_usage_gauges_and_node_sum(kc, testbed, create_pod, namespace):
    cpu = UsageProfile(base=1500)  # millicores, far above the 100m request: usage != request
    mem = UsageProfile(base=2048)  # MiB
    create_pod("const", {**cpu.annotations("cpu"), **mem.annotations("mem")})
    node = wait_for(lambda: get_json(kc, "pod", "const", "-n", namespace)["spec"].get("nodeName"), 20)

    text = wait_for_pod_metric(testbed, node, "pks_pod_cpu_usage_cores", "const")
    assert metric_value(text, "pks_pod_cpu_usage_cores", pod="const") == pytest.approx(1.5)
    assert metric_value(text, "pks_pod_memory_usage_bytes", pod="const") == pytest.approx(2048 * 2**20)
    node_cpu = metric_value(text, "pks_node_cpu_usage_cores", node=node)
    assert node_cpu is not None and node_cpu >= 1.5


@pytest.mark.parametrize(
    "profile",
    [
        UsageProfile(kind="ramp", base=100, peak=2100, period_s=40),
        UsageProfile(kind="square", base=200, peak=1800, period_s=8, on_s=4),
    ],
    ids=["ramp", "square"],
)
def test_time_varying_usage_matches_python_model(kc, testbed, create_pod, namespace, profile):
    name = f"tv-{profile.kind}"
    create_pod(name, profile.annotations("cpu"))
    node = wait_for(lambda: get_json(kc, "pod", name, "-n", namespace)["spec"].get("nodeName"), 20)

    wait_for_pod_metric(testbed, node, "pks_pod_cpu_usage_cores", name)
    observed = []
    for _ in range(6):
        t0 = _pod_age_s(kc, namespace, name)
        value = metric_value(scrape(testbed, f"/metrics/nodes/{node}/metrics/pks"), "pks_pod_cpu_usage_cores", pod=name)
        t1 = _pod_age_s(kc, namespace, name)
        observed.append((t0, t1, value * 1000))
        time.sleep(1.3)

    for t0, t1, v in observed:
        # creationTimestamp has 1 s resolution, so allow the model value anywhere in a widened window.
        candidates = [profile.value_at(max(0.0, t0 - 1.0 + k * 0.1)) for k in range(int((t1 - t0 + 2.0) * 10) + 1)]
        assert min(candidates) - 1 <= v <= max(candidates) + 1, (t0, t1, v)
    if profile.kind == "square":
        assert {round(v) for *_, v in observed} == {200, 1800}, "both square levels should be seen"


def test_node_not_ready_and_recovery(kc, testbed):
    node = "small-005"

    def ready_status():
        n = get_json(kc, "node", node)
        return next(c for c in n["status"]["conditions"] if c["type"] == "Ready")["status"]

    try:
        testbed.set_node_not_ready(node)
        wait_for(lambda: ready_status() == "False", 20, what="node NotReady")
    finally:
        testbed.set_node_not_ready(node, not_ready=False)
    wait_for(lambda: ready_status() == "True", 30, what="node Ready again")
