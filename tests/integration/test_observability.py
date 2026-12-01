"""Phase A step 4 acceptance tests: the external Prometheus scrapes the testbed.

Run with: make cluster-up && make infra-up && make test-integration
"""

from __future__ import annotations

import pytest

from pks.observability import Observability
from pks.workload.usage import UsageProfile

from .conftest import get_json, wait_for

pytestmark = pytest.mark.integration

ALWAYS_EXPECTED = {"prometheus", "kube-apiserver", "kube-scheduler", "kube-controller-manager", "kwok-controller"}


@pytest.fixture(scope="module")
def obs(testbed):
    o = Observability()
    if "pks-prometheus" not in o.running():
        pytest.skip("observability stack not running (make infra-up)")
    return o


def test_all_expected_targets_are_up(obs, topology):
    expected = set(ALWAYS_EXPECTED)
    if "pks-kube-state-metrics" in obs.running():
        expected.add("kube-state-metrics")

    def all_up():
        health = {}
        for t in obs.targets():
            health.setdefault(t["job"], []).append(t["health"])
        ok = all(job in health and set(health[job]) == {"up"} for job in expected)
        node_targets = health.get("kwok-node-metrics", [])
        # one target per (Metric object, node): pks-usage + metrics-resource
        return ok and len(node_targets) == 2 * topology.node_count and set(node_targets) == {"up"}

    wait_for(all_up, timeout_s=45, interval_s=2, what="all Prometheus targets up")


@pytest.mark.parametrize(
    "promql",
    [
        "scheduler_pending_pods",
        "scheduler_schedule_attempts_total",
        "scheduler_scheduling_attempt_duration_seconds_bucket",
        "apiserver_request_total",
        "pks_node_cpu_usage_cores",
        "pks_node_memory_usage_bytes",
    ],
)
def test_key_series_present(obs, promql):
    wait_for(lambda: obs.query(f"count({promql})"), timeout_s=30, interval_s=2, what=promql)


def test_pod_usage_reaches_prometheus_with_node_label(obs, kc, create_pod, namespace):
    create_pod(
        "prom-usage", {**UsageProfile(base=1500).annotations("cpu"), **UsageProfile(base=512).annotations("mem")}
    )
    node = wait_for(lambda: get_json(kc, "pod", "prom-usage", "-n", namespace)["spec"].get("nodeName"), 20)

    def sample():
        r = obs.query(f'pks_pod_cpu_usage_cores{{namespace="{namespace}",pod="prom-usage"}}')
        return r[0] if r else None

    series = wait_for(sample, timeout_s=40, interval_s=2, what="pod usage series in Prometheus")
    assert float(series["value"][1]) == pytest.approx(1.5)
    assert series["metric"]["node"] == node


def test_scheduling_attempts_are_counted(obs, kc, create_pod, namespace):
    q = 'sum(scheduler_schedule_attempts_total{result="scheduled"})'

    def current():
        r = obs.query(q)
        return float(r[0]["value"][1]) if r else 0.0

    before = current()
    for i in range(3):
        create_pod(f"count-{i}", {})
    wait_for(lambda: current() >= before + 3, timeout_s=30, interval_s=2, what="scheduled attempts +3")
