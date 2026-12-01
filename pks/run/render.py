"""Trace row -> Kubernetes Pod manifest for the KWOK testbed."""

from __future__ import annotations

import re

import pandas as pd

from pks.annotations import PREFIX
from pks.workload.trace import Trace

RUN_ID_LABEL = f"{PREFIX}/run-id"
WORKLOAD_ID_LABEL = f"{PREFIX}/workload-id"
WORKLOAD_CLASS_LABEL = f"{PREFIX}/workload-class"
# KWOK never pulls or runs images; this only documents intent (and is what kind would run in Phase F).
PLACEHOLDER_IMAGE = "registry.k8s.io/pause:3.10"
_RUN_ID_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$")


def validate_run_id(run_id: str) -> str:
    if not _RUN_ID_RE.match(run_id):
        raise ValueError(f"run id must be a lowercase DNS label of at most 32 chars, got {run_id!r}")
    return run_id


def pod_name(run_id: str, workload_id: str) -> str:
    return f"{run_id}-{workload_id}"


class KwokPodRenderer:
    def __init__(self, trace: Trace, run_id: str, namespace: str, scheduler_name: str = "default-scheduler") -> None:
        self.trace = trace
        self.run_id = validate_run_id(run_id)
        self.namespace = namespace
        self.scheduler_name = scheduler_name

    def render(self, row: pd.Series) -> dict:
        requests = {"cpu": f"{int(row['cpu_request_m'])}m", "memory": f"{int(row['mem_request_mi'])}Mi"}
        limits = {}
        if int(row["cpu_limit_m"]) > 0:
            limits["cpu"] = f"{int(row['cpu_limit_m'])}m"
        if int(row["mem_limit_mi"]) > 0:
            limits["memory"] = f"{int(row['mem_limit_mi'])}Mi"
        resources = {"requests": requests, **({"limits": limits} if limits else {})}
        spec: dict = {
            "schedulerName": self.scheduler_name,
            "restartPolicy": "Never",
            "terminationGracePeriodSeconds": 0,
            "containers": [{"name": "workload", "image": PLACEHOLDER_IMAGE, "resources": resources}],
        }
        if row["priority_class"]:
            spec["priorityClassName"] = row["priority_class"]
        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": pod_name(self.run_id, row["workload_id"]),
                "namespace": self.namespace,
                "labels": {
                    RUN_ID_LABEL: self.run_id,
                    WORKLOAD_ID_LABEL: row["workload_id"],
                    WORKLOAD_CLASS_LABEL: row["workload_class"],
                },
                "annotations": self.trace.annotations(row),
            },
            "spec": spec,
        }
