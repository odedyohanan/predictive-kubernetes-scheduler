"""Cluster topology: groups of identical virtual nodes, rendered as Kubernetes Node objects for KWOK."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from pks.annotations import NODE_GROUP_LABEL

_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789-")
_NODE_IP_BASE = ipaddress.ip_address("10.200.0.1")


class NodeGroup(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, max_length=40)
    count: int = Field(ge=1, le=5000)
    cpu: str  # Kubernetes quantity, e.g. "8" or "7500m"
    memory: str  # Kubernetes quantity, e.g. "32Gi"
    pods: int = Field(default=110, ge=1)
    labels: dict[str, str] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _dns_label(cls, v: str) -> str:
        if not set(v) <= _NAME_CHARS or v[0] == "-" or v[-1] == "-":
            raise ValueError(f"node group name must be a lowercase DNS label, got {v!r}")
        return v


class Topology(BaseModel):
    model_config = ConfigDict(frozen=True)

    groups: list[NodeGroup] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_names(self) -> Topology:
        names = [g.name for g in self.groups]
        if len(names) != len(set(names)):
            raise ValueError(f"duplicate node group names: {names}")
        return self

    @property
    def node_count(self) -> int:
        return sum(g.count for g in self.groups)

    def node_names(self) -> list[str]:
        return [node_name(g, i) for g in self.groups for i in range(g.count)]

    def render_nodes(self) -> list[dict[str, Any]]:
        out = []
        index = 0
        for g in self.groups:
            for i in range(g.count):
                out.append(render_node(g, i, index))
                index += 1
        return out


def node_name(group: NodeGroup, i: int) -> str:
    return f"{group.name}-{i:03d}"


def render_node(group: NodeGroup, i: int, index: int) -> dict[str, Any]:
    """A Node manifest following kwok's kwokctl node template, with our capacities and labels.

    `index` is the node's position in the whole cluster; it only makes fake IPs and pod CIDRs unique.
    """
    name = node_name(group, i)
    resources = {"cpu": group.cpu, "memory": group.memory, "pods": str(group.pods)}
    labels = {
        "beta.kubernetes.io/arch": "amd64",
        "beta.kubernetes.io/os": "linux",
        "kubernetes.io/arch": "amd64",
        "kubernetes.io/hostname": name,
        "kubernetes.io/os": "linux",
        "kubernetes.io/role": "agent",
        "node-role.kubernetes.io/agent": "",
        "type": "kwok",
        NODE_GROUP_LABEL: group.name,
        **group.labels,
    }
    pod_cidr = f"10.{64 + index // 256}.{index % 256}.0/24"
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {
            "name": name,
            "annotations": {
                "kwok.x-k8s.io/node": "fake",
                "node.alpha.kubernetes.io/ttl": "0",
                "metrics.k8s.io/resource-metrics-path": f"/metrics/nodes/{name}/metrics/resource",
            },
            "labels": labels,
        },
        "spec": {"podCIDR": pod_cidr, "podCIDRs": [pod_cidr]},
        "status": {
            "addresses": [{"address": str(_NODE_IP_BASE + index), "type": "InternalIP"}],
            "allocatable": dict(resources),
            "capacity": dict(resources),
            # nodeInfo is filled in by kwok's node-initialize stage (kubectl rejects a partial one).
        },
    }


def load_topology(path: Path) -> Topology:
    data = yaml.safe_load(path.read_text())
    if isinstance(data, dict) and "topology" in data:
        data = data["topology"]
    return Topology.model_validate(data)
