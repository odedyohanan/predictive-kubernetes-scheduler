"""Record what Kubernetes did with the replayed pods: the ground truth of the dataset.

The core is a pure state machine (`PodTracker.observe`) fed with pod objects; the watch threads only deliver
them. For each pod it emits lifecycle events the first time they are seen:

    created -> scheduled -> running -> succeeded | failed  (and deleted)

Each event carries two times:
- t_api:   the Kubernetes timestamp for the transition (1 s resolution), as epoch seconds;
- t_local: when the recorder observed it, seconds since run start (monotonic, ms resolution).
Events from FailedScheduling are kept separately (message text includes the reasons per node).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

from pks.run.clock import Clock

LIFECYCLE = ("created", "scheduled", "running", "succeeded", "failed", "deleted")


def _epoch(ts: str | None) -> float | None:
    if not ts:
        return None
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def _condition(pod: dict, ctype: str) -> dict | None:
    for c in pod.get("status", {}).get("conditions") or []:
        if c.get("type") == ctype:
            return c
    return None


@dataclass
class PodState:
    name: str
    workload_id: str = ""
    node: str = ""
    phase: str = ""
    cpu_request_m: int = 0
    mem_request_mi: int = 0
    seen: dict[str, float] = field(default_factory=dict)  # event -> t_local
    terminal: bool = False
    deleted: bool = False


def _quantity_m(q: str) -> int:
    """CPU quantity -> millicores ('250m', '1', '1.5')."""
    return int(q[:-1]) if q.endswith("m") else int(round(float(q) * 1000))


_MEM_UNITS = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "K": 10**3, "M": 10**6, "G": 10**9, "T": 10**12}


def _quantity_mi(q: str) -> int:
    for unit, mult in _MEM_UNITS.items():
        if q.endswith(unit):
            return int(round(float(q[: -len(unit)]) * mult / 2**20))
    return int(round(float(q) / 2**20))


def pod_requests(pod: dict) -> tuple[int, int]:
    cpu = mem = 0
    for c in pod.get("spec", {}).get("containers", []):
        req = (c.get("resources") or {}).get("requests") or {}
        if "cpu" in req:
            cpu += _quantity_m(str(req["cpu"]))
        if "memory" in req:
            mem += _quantity_mi(str(req["memory"]))
    return cpu, mem


class PodTracker:
    """Turns successive observations of pods into first-seen lifecycle events. Thread-safe."""

    def __init__(self, clock: Clock, start: float, workload_label: str) -> None:
        self.clock = clock
        self.start = start
        self.workload_label = workload_label
        self.pods: dict[str, PodState] = {}
        self.events: list[dict] = []
        self._lock = threading.Lock()

    def _emit(self, st: PodState, event: str, t_api: float | None, t_local: float, pod: dict | None) -> None:
        if event in st.seen:
            return
        st.seen[event] = t_local
        self.events.append(
            {
                "pod_name": st.name,
                "workload_id": st.workload_id,
                "event": event,
                "t_api": t_api,
                "t_local": round(t_local, 4),
                "node": st.node,
                "phase": st.phase,
                "reason": _reason(pod, event) if pod else "",
            }
        )

    def observe(self, event_type: str, pod: dict) -> None:
        t_local = self.clock.now() - self.start
        meta = pod.get("metadata", {})
        name = meta.get("name", "")
        with self._lock:
            st = self.pods.get(name)
            if st is None:
                st = self.pods[name] = PodState(
                    name=name, workload_id=(meta.get("labels") or {}).get(self.workload_label, "")
                )
                st.cpu_request_m, st.mem_request_mi = pod_requests(pod)
            status = pod.get("status", {}) or {}
            st.phase = status.get("phase", st.phase) or st.phase
            st.node = pod.get("spec", {}).get("nodeName") or st.node

            self._emit(st, "created", _epoch(meta.get("creationTimestamp")), t_local, pod)
            sched = _condition(pod, "PodScheduled")
            if st.node:
                t = _epoch(sched.get("lastTransitionTime")) if sched and sched.get("status") == "True" else None
                self._emit(st, "scheduled", t, t_local, pod)
            if st.phase in ("Running", "Succeeded", "Failed") and st.node:
                self._emit(st, "running", _epoch(status.get("startTime")), t_local, pod)
            if st.phase in ("Succeeded", "Failed"):
                st.terminal = True
                self._emit(st, st.phase.lower(), _finished_at(pod), t_local, pod)
            if event_type == "DELETED":
                st.deleted = True
                self._emit(st, "deleted", None, t_local, pod)

    def relist(self, pods: list[dict]) -> None:
        """Full current set after a (re-)list. Pods we knew that are gone were deleted while not watching."""
        names = set()
        for p in pods:
            names.add(p["metadata"]["name"])
            self.observe("MODIFIED", p)
        t_local = self.clock.now() - self.start
        with self._lock:
            for name, st in self.pods.items():
                if name not in names and not st.deleted:
                    st.deleted = True
                    self._emit(st, "deleted", None, t_local, None)

    # ---- views ------------------------------------------------------------------------------
    def snapshot(self) -> list[PodState]:
        with self._lock:
            return [PodState(**{**s.__dict__, "seen": dict(s.seen)}) for s in self.pods.values()]

    def all_terminal(self, expected: int) -> bool:
        with self._lock:
            done = sum(1 for s in self.pods.values() if s.terminal or s.deleted)
            return len(self.pods) >= expected and done >= expected

    def lifecycle_frame(self) -> pd.DataFrame:
        with self._lock:
            return pd.DataFrame(self.events, columns=list(_EVENT_COLUMNS))


_EVENT_COLUMNS = ("pod_name", "workload_id", "event", "t_api", "t_local", "node", "phase", "reason")


def _reason(pod: dict, event: str) -> str:
    if event == "scheduled":
        c = _condition(pod, "PodScheduled")
        return (c or {}).get("reason", "") or ""
    if event in ("succeeded", "failed"):
        for cs in pod.get("status", {}).get("containerStatuses") or []:
            term = (cs.get("state") or {}).get("terminated")
            if term:
                return term.get("reason", "") or ""
    return ""


def _finished_at(pod: dict) -> float | None:
    times = []
    for cs in pod.get("status", {}).get("containerStatuses") or []:
        term = (cs.get("state") or {}).get("terminated")
        if term and term.get("finishedAt"):
            times.append(_epoch(term["finishedAt"]))
    return max(times) if times else None


class FailedSchedulingLog:
    """Collects FailedScheduling events (Event objects; aggregated by the apiserver, so `count` grows)."""

    def __init__(self, clock: Clock, start: float) -> None:
        self.clock = clock
        self.start = start
        self.rows: dict[tuple[str, str], dict] = {}
        self._lock = threading.Lock()

    def observe(self, event_type: str, ev: dict) -> None:
        if ev.get("reason") != "FailedScheduling":
            return
        obj = ev.get("involvedObject", {})
        uid = ev.get("metadata", {}).get("uid", "")
        with self._lock:
            row = self.rows.setdefault(
                (obj.get("name", ""), uid),
                {"pod_name": obj.get("name", ""), "first_t_local": round(self.clock.now() - self.start, 4)},
            )
            row.update(
                {
                    "last_t_local": round(self.clock.now() - self.start, 4),
                    "count": int(ev.get("count") or (ev.get("series") or {}).get("count") or 1),
                    "message": ev.get("message", "") or ev.get("note", ""),
                }
            )

    def relist(self, events: list[dict]) -> None:
        for e in events:
            self.observe("MODIFIED", e)

    def frame(self) -> pd.DataFrame:
        with self._lock:
            return pd.DataFrame(
                list(self.rows.values()), columns=["pod_name", "first_t_local", "last_t_local", "count", "message"]
            )
