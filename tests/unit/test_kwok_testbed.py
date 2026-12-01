import json

import pytest

from pks.testbed.base import TestbedError
from pks.testbed.kwok import KwokTestbed
from pks.testbed.topology import NodeGroup, Topology
from pks.versions import Versions


class FakeRunner:
    def __init__(self, clusters: str = ""):
        self.calls: list[tuple[list[str], dict | None, str | None]] = []
        self.clusters = clusters

    def __call__(self, argv, env=None, stdin=None):
        self.calls.append((list(argv), env, stdin))
        if list(argv[:3]) == ["kwokctl", "get", "clusters"]:
            return self.clusters
        return ""

    def argvs(self):
        return [c[0] for c in self.calls]


V = Versions(kube="v1.35.7", kwok="v0.8.0", cluster_name="pks", kwok_runtime="docker")


def test_create_passes_pins_scheduler_config_and_crds():
    r = FakeRunner()
    KwokTestbed(V, runner=r).create()
    create = next(c for c in r.calls if c[0][:3] == ["kwokctl", "create", "cluster"])
    argv, env, _ = create
    assert env == {"KWOK_KUBE_VERSION": "v1.35.7"}
    assert argv[argv.index("--name") + 1] == "pks"
    assert argv[argv.index("--runtime") + 1] == "docker"
    assert argv[argv.index("--kube-scheduler-config") + 1].endswith("infrastructure/kwok/scheduler-config.yaml")
    assert set(argv[argv.index("--enable-crds") + 1].split(",")) >= {"Stage", "Metric", "ClusterResourceUsage"}
    # KWOK configs are applied after the cluster exists
    applies = [a for a in r.argvs() if "apply" in a]
    assert applies and any(x.endswith("infrastructure/kwok/stages") for x in applies[0])


def test_create_refuses_existing_cluster():
    with pytest.raises(TestbedError, match="already exists"):
        KwokTestbed(V, runner=FakeRunner(clusters="pks\n")).create()


def test_destroy_is_noop_when_absent():
    r = FakeRunner(clusters="other\n")
    KwokTestbed(V, runner=r).destroy()
    assert not any(a[:2] == ["kwokctl", "delete"] for a in r.argvs())


def test_destroy_deletes_existing():
    r = FakeRunner(clusters="pks\n")
    KwokTestbed(V, runner=r).destroy()
    assert ["kwokctl", "delete", "cluster", "--name", "pks"] in r.argvs()


def test_apply_topology_sends_node_list_on_stdin():
    r = FakeRunner()
    KwokTestbed(V, runner=r).apply_topology(Topology(groups=[NodeGroup(name="a", count=2, cpu="1", memory="1Gi")]))
    argv, _, stdin = r.calls[-1]
    assert argv[0] == "kubectl" and argv[-3:] == ["apply", "-f", "-"]
    doc = json.loads(stdin)
    assert doc["kind"] == "List" and [n["metadata"]["name"] for n in doc["items"]] == ["a-000", "a-001"]


def test_node_not_ready_label_toggle():
    r = FakeRunner()
    tb = KwokTestbed(V, runner=r)
    tb.set_node_not_ready("a-000")
    tb.set_node_not_ready("a-000", not_ready=False)
    assert r.argvs()[0][-3:] == ["a-000", "node-not-ready.stage.kwok.x-k8s.io=true", "--overwrite"]
    assert r.argvs()[1][-2] == "node-not-ready.stage.kwok.x-k8s.io-"


def test_names_derived_from_cluster_name():
    tb = KwokTestbed(V, runner=FakeRunner())
    assert tb.context == "kwok-pks"
    assert tb.docker_network() == "kwok-pks"
    assert tb.container("kube-scheduler") == "kwok-pks-kube-scheduler"
    assert tb.kubeconfig_path().parts[-3:] == ("clusters", "pks", "kubeconfig.yaml")


def test_destroy_detaches_foreign_containers_before_delete():
    """kwokctl cannot remove the cluster network while e.g. Prometheus is still attached."""

    class R(FakeRunner):
        def __call__(self, argv, env=None, stdin=None):
            if list(argv[:3]) == ["docker", "network", "inspect"]:
                self.calls.append((list(argv), env, stdin))
                return "kwok-pks-kube-apiserver kwok-pks-etcd pks-prometheus "
            return super().__call__(argv, env, stdin)

    r = R(clusters="pks\n")
    KwokTestbed(V, runner=r).destroy()
    argvs = r.argvs()
    disconnects = [a for a in argvs if a[:3] == ["docker", "network", "disconnect"]]
    assert disconnects == [["docker", "network", "disconnect", "kwok-pks", "pks-prometheus"]]
    assert argvs.index(disconnects[0]) < argvs.index(["kwokctl", "delete", "cluster", "--name", "pks"])
