"""Periodic node state: allocatable capacity vs. resources requested by the run's pods (observed_k8s).

Requested resources are computed from the recorder's pod cache (pods bound to the node and not yet
terminal), so this costs one node list per interval and nothing per pod.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

import pandas as pd

from pks.run.clock import Clock
from pks.run.recorder import PodTracker, _quantity_m, _quantity_mi

NODE_COLUMNS = (
    "t_local",
    "node",
    "ready",
    "cpu_alloc_m",
    "mem_alloc_mi",
    "cpu_requested_m",
    "mem_requested_mi",
    "pod_count",
)


def node_rows(t_local: float, nodes: list[dict], tracker: PodTracker) -> list[dict]:
    per_node: dict[str, list[int]] = {}
    for st in tracker.snapshot():
        if st.node and not st.terminal and not st.deleted:
            acc = per_node.setdefault(st.node, [0, 0, 0])
            acc[0] += st.cpu_request_m
            acc[1] += st.mem_request_mi
            acc[2] += 1
    rows = []
    for n in nodes:
        name = n["metadata"]["name"]
        alloc = n.get("status", {}).get("allocatable", {})
        ready = any(
            c.get("type") == "Ready" and c.get("status") == "True" for c in n.get("status", {}).get("conditions") or []
        )
        cpu, mem, count = per_node.get(name, [0, 0, 0])
        rows.append(
            {
                "t_local": round(t_local, 3),
                "node": name,
                "ready": ready,
                "cpu_alloc_m": _quantity_m(str(alloc.get("cpu", "0"))),
                "mem_alloc_mi": _quantity_mi(str(alloc.get("memory", "0"))),
                "cpu_requested_m": cpu,
                "mem_requested_mi": mem,
                "pod_count": count,
            }
        )
    return rows


class NodeSampler:
    def __init__(
        self,
        list_nodes: Callable[[], list[dict]],
        tracker: PodTracker,
        clock: Clock,
        start: float,
        interval_s: float = 5.0,
    ) -> None:
        self.list_nodes = list_nodes
        self.tracker = tracker
        self.clock = clock
        self.start = start
        self.interval_s = interval_s
        self.rows: list[dict] = []
        self.errors = 0
        self.stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def sample_once(self) -> None:
        try:
            nodes = self.list_nodes()
        except Exception:
            self.errors += 1
            return
        self.rows.extend(node_rows(self.clock.now() - self.start, nodes, self.tracker))

    def _loop(self) -> None:
        next_t = self.clock.now()
        while not self.stop_event.is_set():
            self.sample_once()
            next_t += self.interval_s
            if not self.clock.sleep_until(next_t, self.stop_event):
                break

    def start_thread(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="node-sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self._thread:
            self._thread.join(timeout=10)

    def frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows, columns=list(NODE_COLUMNS))
