"""Observability stack (Prometheus, Grafana, optional kube-state-metrics) in Docker Compose, outside the cluster.

The stack outlives clusters. Linking it to a cluster takes three steps (`link`):
1. copy the cluster's admin certificate and a container-reachable kubeconfig into .pks/cluster/
   (the cluster's own pki directory is deleted and recreated with each cluster, which would leave a
   bind mount pointing at a deleted directory);
2. connect the containers to the cluster's docker network (kwok-<cluster>), recreated with each cluster;
3. restart kube-state-metrics, which reads its kubeconfig only at startup.
Prometheus re-reads certificate files on its own.
"""

from __future__ import annotations

import json
import shutil
import urllib.request
from collections.abc import Sequence
from pathlib import Path

import yaml

from pks.testbed.base import TestbedError
from pks.testbed.kwok import KwokTestbed, Runner, subprocess_runner
from pks.versions import REPO_ROOT

COMPOSE_FILE = REPO_ROOT / "infrastructure" / "compose.yaml"
VERSIONS_ENV = REPO_ROOT / "infrastructure" / "versions.env"
CREDENTIALS_DIR = REPO_ROOT / ".pks" / "cluster"
PROMETHEUS_URL = "http://127.0.0.1:9090"
GRAFANA_URL = "http://127.0.0.1:3000"
CONTAINERS = ("pks-prometheus", "pks-grafana", "pks-kube-state-metrics")
KSM_PROFILE = "kube-state-metrics"
# Only these need the cluster network; Grafana talks to Prometheus on the compose network.
CLUSTER_FACING = ("pks-prometheus", "pks-kube-state-metrics")


class Observability:
    def __init__(self, runner: Runner = subprocess_runner, credentials_dir: Path = CREDENTIALS_DIR) -> None:
        self.run = runner
        self.credentials_dir = credentials_dir

    # ---- compose ----------------------------------------------------------------------------
    def compose(self, *args: str, with_ksm: bool = False) -> str:
        profile = ["--profile", KSM_PROFILE] if with_ksm else []
        return self.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE), "--env-file", str(VERSIONS_ENV), *profile, *args], None, None
        )

    def up(self, with_ksm: bool = False) -> None:
        self.credentials_dir.mkdir(parents=True, exist_ok=True)  # bind-mount source must exist
        self.compose("up", "-d", "--wait", with_ksm=with_ksm)

    def down(self, remove_data: bool = False) -> None:
        self.compose("down", *(["--volumes"] if remove_data else []), with_ksm=True)

    def running(self) -> list[str]:
        out = self.run(["docker", "ps", "--format", "{{.Names}}"], None, None)
        return [c for c in out.split() if c in CONTAINERS]

    # ---- linking to a cluster ---------------------------------------------------------------
    def link(self, testbed: KwokTestbed) -> list[str]:
        """Point the running stack at `testbed`. Returns the containers that were connected."""
        running = self.running()
        if not running:
            return []
        self.refresh_credentials(testbed)
        network = testbed.docker_network()
        connected = []
        if network:
            for c in CLUSTER_FACING:
                if c in running:
                    self.connect(c, network)
                    connected.append(c)
        if "pks-kube-state-metrics" in running:
            self.run(["docker", "restart", "pks-kube-state-metrics"], None, None)
        return connected

    def connect(self, container: str, network: str) -> None:
        try:
            self.run(["docker", "network", "connect", network, container], None, None)
        except TestbedError as e:
            if "already exists" not in str(e):
                raise

    def refresh_credentials(self, testbed: KwokTestbed) -> None:
        """Copy admin cert/key and write a kubeconfig whose server is the apiserver's container name."""
        d = self.credentials_dir
        d.mkdir(parents=True, exist_ok=True)
        pki = testbed.pki_dir()
        for name in ("admin.crt", "admin.key", "ca.crt"):
            # write in place (same file), so long-running readers of the mounted directory see the update
            (d / name).write_bytes((pki / name).read_bytes())
        (d / "kubeconfig.yaml").write_text(yaml.safe_dump(container_kubeconfig(testbed), sort_keys=False))

    # ---- queries ----------------------------------------------------------------------------
    @staticmethod
    def targets() -> list[dict]:
        """Active Prometheus targets: [{'job':..., 'health':..., 'lastError':..., 'scrapeUrl':...}]."""
        data = _get_json(f"{PROMETHEUS_URL}/api/v1/targets?state=active")
        return [
            {
                "job": t["labels"].get("job", ""),
                "health": t["health"],
                "lastError": t.get("lastError", ""),
                "scrapeUrl": t.get("scrapeUrl", ""),
            }
            for t in data["data"]["activeTargets"]
        ]

    @staticmethod
    def query(promql: str) -> list[dict]:
        from urllib.parse import quote

        return _get_json(f"{PROMETHEUS_URL}/api/v1/query?query={quote(promql)}")["data"]["result"]


def container_kubeconfig(testbed: KwokTestbed) -> dict:
    """Kubeconfig for containers on the cluster network, with paths inside the container (/pks/cluster)."""
    return {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [
            {
                "name": testbed.name,
                "cluster": {
                    "server": f"https://{testbed.container('kube-apiserver')}:6443",
                    "certificate-authority": "/pks/cluster/ca.crt",
                    "tls-server-name": "localhost",  # apiserver cert SANs include localhost, not the container name
                },
            }
        ],
        "users": [
            {
                "name": "admin",
                "user": {"client-certificate": "/pks/cluster/admin.crt", "client-key": "/pks/cluster/admin.key"},
            }
        ],
        "contexts": [{"name": testbed.name, "context": {"cluster": testbed.name, "user": "admin"}}],
        "current-context": testbed.name,
    }


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 - fixed local URL
        return json.loads(resp.read())


def docker_available(runner: Runner = subprocess_runner) -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        runner(["docker", "info", "--format", "{{.ServerVersion}}"], None, None)
        return True
    except TestbedError:
        return False


def summarize_targets(targets: Sequence[dict]) -> dict[str, str]:
    """job -> 'up' | 'down' | 'k/n up' (several targets per job, e.g. one per node)."""
    jobs: dict[str, list[str]] = {}
    for t in targets:
        jobs.setdefault(t["job"], []).append(t["health"])
    out = {}
    for job, health in sorted(jobs.items()):
        ups = health.count("up")
        out[job] = ("up" if ups else "down") if len(health) == 1 else f"{ups}/{len(health)} up"
    return out
