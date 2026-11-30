"""Fixtures for tests against a running KWOK cluster (`make cluster-up` first)."""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from datetime import datetime

import pytest

from pks.testbed.kwok import KwokTestbed
from pks.testbed.topology import load_topology
from pks.versions import REPO_ROOT

NAMESPACE = "pks-it"
CURL_IMAGE = "curlimages/curl:8.11.1"
TOPOLOGY_FILE = REPO_ROOT / "scenarios/topologies/small.yaml"


@pytest.fixture(scope="session")
def testbed() -> KwokTestbed:
    tb = KwokTestbed()
    if not tb.exists():
        pytest.skip(f"KWOK cluster {tb.name!r} not running (make cluster-up)")
    return tb


@pytest.fixture(scope="session")
def topology():
    return load_topology(TOPOLOGY_FILE)


@pytest.fixture(scope="session")
def kc(testbed) -> Callable[..., str]:
    def _kc(*args: str, stdin: str | None = None) -> str:
        return testbed.kubectl(*args, stdin=stdin)

    return _kc


@pytest.fixture(scope="session")
def namespace(kc):
    # A namespace left Terminating by a previous run refuses new pods; wait until it is gone.
    kc("delete", "namespace", NAMESPACE, "--ignore-not-found", "--wait=true", "--timeout=60s")
    kc("apply", "-f", "-", stdin=json.dumps({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE}}))
    yield NAMESPACE
    kc("delete", "namespace", NAMESPACE, "--ignore-not-found", "--wait=true", "--timeout=60s")


def pod_manifest(name: str, annotations: dict[str, str], cpu: str = "100m", memory: str = "128Mi") -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": NAMESPACE, "annotations": annotations},
        "spec": {
            "containers": [{"name": "c", "image": "busybox", "resources": {"requests": {"cpu": cpu, "memory": memory}}}]
        },
    }


@pytest.fixture
def create_pod(kc, namespace):
    def _create(name: str, annotations: dict[str, str], **kw) -> None:
        kc("apply", "-f", "-", stdin=json.dumps(pod_manifest(name, annotations, **kw)))

    return _create


def get_json(kc, *args: str) -> dict:
    return json.loads(kc("get", *args, "-o", "json"))


def wait_for(predicate: Callable[[], object], timeout_s: float, interval_s: float = 0.5, what: str = "condition"):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval_s)
    raise AssertionError(f"timed out after {timeout_s}s waiting for {what}")


def parse_time(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def scrape(testbed: KwokTestbed, path: str) -> str:
    """Fetch a kwok-controller metrics path from a container on the cluster's docker network
    (the same network position an external Prometheus will have)."""
    url = f"http://{testbed.container('kwok-controller')}:10247{path}"
    res = subprocess.run(
        ["docker", "run", "--rm", "--network", testbed.docker_network(), CURL_IMAGE, "-sf", url],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    return res.stdout


def wait_for_pod_metric(testbed: KwokTestbed, node: str, name: str, pod: str, timeout_s: float = 20) -> str:
    """Scrape until the pod's series appears. kwok starts reporting a pod shortly after it is scheduled
    (once it is Running), so the first scrape right after binding can miss it."""
    path = f"/metrics/nodes/{node}/metrics/pks"

    def attempt() -> str | None:
        text = scrape(testbed, path)
        return text if metric_value(text, name, pod=pod) is not None else None

    return wait_for(attempt, timeout_s, what=f"{name} for pod {pod}")


def metric_value(text: str, name: str, **labels: str) -> float | None:
    for line in text.splitlines():
        if not line.startswith(name + "{") and not line.startswith(name + " "):
            continue
        if all(re.search(rf'{k}="{re.escape(v)}"', line) for k, v in labels.items()):
            return float(line.rsplit(" ", 1)[1])
    return None
