"""Clocks. Run-relative time uses a monotonic clock; the wall-clock start is kept to join with Prometheus."""

from __future__ import annotations

import threading
import time
from typing import Protocol


class Clock(Protocol):
    def now(self) -> float:
        """Monotonic seconds (arbitrary origin)."""

    def wall(self) -> float:
        """Unix epoch seconds."""

    def sleep_until(self, t: float, stop: threading.Event | None = None) -> bool:
        """Sleep until now() >= t. Returns False if `stop` was set first."""


class RealClock:
    def now(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()

    def sleep_until(self, t: float, stop: threading.Event | None = None) -> bool:
        while True:
            remaining = t - time.monotonic()
            if remaining <= 0:
                return True
            if stop is not None:
                if stop.wait(min(remaining, 0.5)):
                    return False
            else:
                time.sleep(min(remaining, 0.5))


class FakeClock:
    """Deterministic clock for tests: sleeping advances time instantly."""

    def __init__(self, start: float = 1000.0, wall_start: float = 1.7e9) -> None:
        self._t = start
        self._wall_offset = wall_start - start
        self._lock = threading.Lock()

    def now(self) -> float:
        with self._lock:
            return self._t

    def wall(self) -> float:
        return self.now() + self._wall_offset

    def advance(self, dt: float) -> None:
        with self._lock:
            self._t += dt

    def sleep_until(self, t: float, stop: threading.Event | None = None) -> bool:
        if stop is not None and stop.is_set():
            return False
        with self._lock:
            self._t = max(self._t, t)
        return True
