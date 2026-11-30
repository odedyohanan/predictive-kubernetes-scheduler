import pytest
from pydantic import ValidationError

from pks.annotations import NODE_GROUP_LABEL
from pks.testbed.topology import NodeGroup, Topology, load_topology
from pks.versions import REPO_ROOT


def topo() -> Topology:
    return Topology(
        groups=[
            NodeGroup(name="a", count=2, cpu="4", memory="16Gi"),
            NodeGroup(name="b", count=1, cpu="8", memory="32Gi", pods=50, labels={"zone": "z1"}),
        ]
    )


def test_render_names_resources_and_labels():
    nodes = topo().render_nodes()
    assert [n["metadata"]["name"] for n in nodes] == ["a-000", "a-001", "b-000"]
    b = nodes[2]
    assert b["status"]["allocatable"] == {"cpu": "8", "memory": "32Gi", "pods": "50"}
    assert b["status"]["capacity"] == b["status"]["allocatable"]
    assert b["metadata"]["labels"][NODE_GROUP_LABEL] == "b"
    assert b["metadata"]["labels"]["zone"] == "z1"
    assert b["metadata"]["labels"]["type"] == "kwok"
    assert b["metadata"]["annotations"]["kwok.x-k8s.io/node"] == "fake"


def test_render_unique_ips_and_cidrs_beyond_256_nodes():
    t = Topology(groups=[NodeGroup(name="n", count=300, cpu="1", memory="1Gi")])
    nodes = t.render_nodes()
    ips = {n["status"]["addresses"][0]["address"] for n in nodes}
    cidrs = {n["spec"]["podCIDR"] for n in nodes}
    assert len(ips) == len(cidrs) == 300


def test_rendered_nodes_have_no_partial_nodeinfo():
    # kubectl rejects a partial status.nodeInfo; kwok's node-initialize stage fills it.
    assert all("nodeInfo" not in n["status"] for n in topo().render_nodes())


@pytest.mark.parametrize("bad", ["Upper", "-x", "x-", "a_b", ""])
def test_group_name_must_be_dns_label(bad):
    with pytest.raises(ValidationError):
        NodeGroup(name=bad, count=1, cpu="1", memory="1Gi")


def test_duplicate_group_names_rejected():
    g = NodeGroup(name="a", count=1, cpu="1", memory="1Gi")
    with pytest.raises(ValidationError, match="duplicate"):
        Topology(groups=[g, g])


def test_small_topology_file():
    t = load_topology(REPO_ROOT / "scenarios/topologies/small.yaml")
    assert t.node_count == 12
    assert sum(int(g.cpu) * g.count for g in t.groups) == 88
    assert len(set(t.node_names())) == 12
