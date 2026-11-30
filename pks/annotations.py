"""Annotation and label keys shared between the Python layer and the KWOK configs (infrastructure/kwok/)."""

PREFIX = "pks.sim"

# Pod running time; read by the pod-complete-trace Stage. Value: Go duration string, e.g. "347s".
DURATION = f"{PREFIX}/duration"

# Usage profile parameters; read by the usage-from-profile ClusterResourceUsage. <r> is "cpu" or "mem".
USAGE_FIELDS = ("profile", "base", "peak", "period-s", "on-s")


def usage_key(resource: str, field: str) -> str:
    if resource not in ("cpu", "mem"):
        raise ValueError(f"resource must be 'cpu' or 'mem', got {resource!r}")
    if field not in USAGE_FIELDS:
        raise ValueError(f"unknown usage field {field!r}")
    return f"{PREFIX}/{resource}-{field}"


# Node labels
NODE_GROUP_LABEL = f"{PREFIX}/node-group"
# kwok's node-not-ready chaos Stage (copied unchanged from upstream) is triggered by this label.
NODE_NOT_READY_LABEL = "node-not-ready.stage.kwok.x-k8s.io"
