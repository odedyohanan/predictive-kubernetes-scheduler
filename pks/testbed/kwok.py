"""KWOK testbed: a real kube-apiserver and kube-scheduler with virtual nodes, managed through kwokctl.

All KWOK behaviour (lifecycle stages, synthetic usage, metrics) is enabled as CRDs and applied from
infrastructure/kwok/ with kubectl, so it is visible and editable in the running cluster:

    kubectl get stages,clusterresourceusages,metrics

Enabling the Stage CRD means kwokctl loads *no* default stages; the project owns all of them.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from pks.annotations import NODE_NOT_READY_LABEL
from pks.testbed.base import TestbedError
from pks.testbed.topology import Topology
from pks.versions import REPO_ROOT, Versions, load_versions

KWOK_DIR = REPO_ROOT / "infrastructure" / "kwok"
CRDS = ("Stage", "Metric", "ClusterResourceUsage", "ResourceUsage")

# (argv, extra env, stdin) -> stdout
Runner = Callable[[Sequence[str], dict[str, str] | None, str | None], str]


def subprocess_runner(argv: Sequence[str], env: dict[str, str] | None = None, stdin: str | None = None) -> str:
    full_env = {**os.environ, **(env or {})}
    try:
        res = subprocess.run(list(argv), input=stdin, capture_output=True, text=True, env=full_env, timeout=600)
    except FileNotFoundError as e:
        raise TestbedError(f"command not found: {argv[0]}") from e
    if res.returncode != 0:
        raise TestbedError(f"{' '.join(argv[:3])} ... failed ({res.returncode}): {res.stderr.strip()[-2000:]}")
    return res.stdout


class KwokTestbed:
    def __init__(
        self,
        versions: Versions | None = None,
        name: str | None = None,
        runner: Runner = subprocess_runner,
        kwok_dir: Path = KWOK_DIR,
    ) -> None:
        self.versions = versions or load_versions()
        self.name = name or self.versions.cluster_name
        self.run = runner
        self.kwok_dir = kwok_dir

    # ---- lifecycle --------------------------------------------------------------------------
    @property
    def context(self) -> str:
        return f"kwok-{self.name}"

    def exists(self) -> bool:
        out = self.run(["kwokctl", "get", "clusters"], None, None)
        return self.name in out.split()

    def create_args(self) -> list[str]:
        return [
            "kwokctl",
            "create",
            "cluster",
            "--name",
            self.name,
            "--runtime",
            self.versions.kwok_runtime,
            "--kube-scheduler-config",
            str(self.kwok_dir / "scheduler-config.yaml"),
            "--enable-crds",
            ",".join(CRDS),
            "--disable-qps-limits",
            "--wait",
            "5m",
        ]

    def create(self) -> None:
        if self.exists():
            raise TestbedError(f"cluster {self.name!r} already exists (run cluster-down first)")
        self.run(self.create_args(), {"KWOK_KUBE_VERSION": self.versions.kube}, None)
        self.apply_kwok_configs()

    def apply_kwok_configs(self) -> None:
        """Apply stages, usage model and metrics. Must happen before nodes exist (node-initialize stage)."""
        self.kubectl(
            "wait",
            "--for=condition=Established",
            "--timeout=120s",
            *[f"crd/{p}.kwok.x-k8s.io" for p in ("stages", "metrics", "clusterresourceusages")],
        )
        self.kubectl("apply", "-f", str(self.kwok_dir / "stages"), "-f", str(self.kwok_dir / "metrics"))

    def destroy(self) -> None:
        if self.exists():
            self.run(["kwokctl", "delete", "cluster", "--name", self.name], None, None)

    # ---- topology ---------------------------------------------------------------------------
    def apply_topology(self, topology: Topology) -> None:
        doc = {"apiVersion": "v1", "kind": "List", "items": topology.render_nodes()}
        self.kubectl("apply", "-f", "-", stdin=json.dumps(doc))

    def wait_ready(self, timeout_s: int = 120) -> None:
        self.kubectl("wait", "--for=condition=Ready", "nodes", "--all", f"--timeout={timeout_s}s")

    def set_node_not_ready(self, node: str, not_ready: bool = True) -> None:
        """Failure injection through kwok's node-not-ready chaos stage."""
        value = f"{NODE_NOT_READY_LABEL}=true" if not_ready else f"{NODE_NOT_READY_LABEL}-"
        self.kubectl("label", "node", node, value, "--overwrite")

    # ---- access -----------------------------------------------------------------------------
    def kubeconfig_path(self) -> Path:
        return Path.home() / ".kwok" / "clusters" / self.name / "kubeconfig.yaml"

    def pki_dir(self) -> Path:
        return Path.home() / ".kwok" / "clusters" / self.name / "pki"

    def docker_network(self) -> str | None:
        return f"kwok-{self.name}" if self.versions.kwok_runtime == "docker" else None

    def container(self, component: str) -> str:
        """Docker container name of a control-plane component, e.g. 'kube-scheduler'."""
        return f"kwok-{self.name}-{component}"

    def kubectl(self, *args: str, stdin: str | None = None) -> str:
        return self.run(["kubectl", "--kubeconfig", str(self.kubeconfig_path()), *args], None, stdin)
