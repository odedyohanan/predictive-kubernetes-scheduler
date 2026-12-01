"""Replay a trace: create each pod at its planned arrival time.

Arrival time is the experimental variable, so the replayer measures its own accuracy: for every pod it
records the planned time, when the create request was sent, and when the API acknowledged it (all relative to
the run start, monotonic clock). Creates are dispatched to a small thread pool so one slow API call does not
delay the arrivals behind it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pandas as pd

from pks.run.clock import Clock
from pks.run.render import KwokPodRenderer
from pks.workload.trace import Trace

# (namespace, pod manifest) -> None; raises on failure
PodCreator = Callable[[str, dict], None]


@dataclass
class Submission:
    workload_id: str
    pod_name: str
    planned_s: float
    submit_s: float | None = None
    ack_s: float | None = None
    error: str = ""


class Replayer:
    def __init__(self, creator: PodCreator, clock: Clock, workers: int = 8) -> None:
        self.creator = creator
        self.clock = clock
        self.workers = workers
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    def run(self, trace: Trace, renderer: KwokPodRenderer, start: float) -> pd.DataFrame:
        """Blocks until every pod has been submitted (or stop() was called). `start` is clock.now() of t=0."""
        subs: list[Submission] = []
        lock = threading.Lock()

        def create(sub: Submission, manifest: dict) -> None:
            try:
                self.creator(renderer.namespace, manifest)
            except Exception as e:  # recorded, never raised: one failed create must not stop the run
                sub.error = f"{type(e).__name__}: {str(e)[:300]}"
            finally:
                sub.ack_s = self.clock.now() - start

        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="replay") as pool:
            for _, row in trace.df.iterrows():
                planned = float(row["arrival_s"])
                if not self.clock.sleep_until(start + planned, self.stop_event):
                    break
                manifest = renderer.render(row)
                sub = Submission(row["workload_id"], manifest["metadata"]["name"], planned)
                sub.submit_s = self.clock.now() - start
                with lock:
                    subs.append(sub)
                pool.submit(create, sub, manifest)

        df = pd.DataFrame([s.__dict__ for s in subs], columns=list(Submission.__dataclass_fields__))
        df["lateness_ms"] = (df["submit_s"] - df["planned_s"]) * 1000.0
        df["create_latency_ms"] = (df["ack_s"] - df["submit_s"]) * 1000.0
        return df
