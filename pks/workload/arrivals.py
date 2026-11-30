"""Arrival processes: when workloads are submitted.

Each process returns sorted arrival times in [0, horizon_s) plus a per-arrival `regime` label, the hidden
ground truth of the process (for analysis only; no scheduler may see it). Only `rng.random()` is used.

- poisson:  homogeneous Poisson, constant rate. Memoryless: nothing to forecast beyond the mean.
- mmpp:     2-state Markov-modulated Poisson (calm / burst). Bursts arrive at random times; their onset is
            unpredictable, but a burst, once started, persists for a while (autocorrelation).
- periodic: non-homogeneous Poisson with a sinusoidal rate (thinning). A learnable daily-cycle-like pattern.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field


def _exp(rng: np.random.Generator, mean: float) -> float:
    return -mean * math.log1p(-rng.random())


class _Base(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Poisson(_Base):
    kind: Literal["poisson"] = "poisson"
    rate_per_s: float = Field(gt=0)

    def mean_rate(self) -> float:
        return self.rate_per_s

    def sample(self, rng: np.random.Generator, horizon_s: float) -> tuple[np.ndarray, np.ndarray]:
        times = []
        t = _exp(rng, 1 / self.rate_per_s)
        while t < horizon_s:
            times.append(t)
            t += _exp(rng, 1 / self.rate_per_s)
        arr = np.asarray(times, dtype=float)
        return arr, np.full(arr.shape, "steady", dtype=object)


class MMPP(_Base):
    """Two-state Markov-modulated Poisson process. State 0 = calm, 1 = burst; starts in calm."""

    kind: Literal["mmpp"] = "mmpp"
    calm_rate_per_s: float = Field(ge=0)
    burst_rate_per_s: float = Field(gt=0)
    calm_mean_dwell_s: float = Field(gt=0)
    burst_mean_dwell_s: float = Field(gt=0)

    def mean_rate(self) -> float:
        c, b = self.calm_mean_dwell_s, self.burst_mean_dwell_s
        return (self.calm_rate_per_s * c + self.burst_rate_per_s * b) / (c + b)

    def sample(self, rng: np.random.Generator, horizon_s: float) -> tuple[np.ndarray, np.ndarray]:
        times: list[float] = []
        regimes: list[str] = []
        t, state = 0.0, 0
        while t < horizon_s:
            dwell = _exp(rng, self.burst_mean_dwell_s if state else self.calm_mean_dwell_s)
            end = min(t + dwell, horizon_s)
            rate = self.burst_rate_per_s if state else self.calm_rate_per_s
            if rate > 0:
                a = t + _exp(rng, 1 / rate)
                while a < end:
                    times.append(a)
                    regimes.append("burst" if state else "calm")
                    a += _exp(rng, 1 / rate)
            t, state = end, 1 - state
        return np.asarray(times, dtype=float), np.asarray(regimes, dtype=object)


class Periodic(_Base):
    """Rate(t) = base * (1 + amplitude * sin(2*pi*t/period + phase)), sampled by Lewis-Shedler thinning."""

    kind: Literal["periodic"] = "periodic"
    base_rate_per_s: float = Field(gt=0)
    amplitude: float = Field(ge=0, le=1)
    period_s: float = Field(gt=0)
    phase_rad: float = 0.0

    def rate(self, t: np.ndarray | float) -> np.ndarray | float:
        return self.base_rate_per_s * (
            1 + self.amplitude * np.sin(2 * np.pi * np.asarray(t) / self.period_s + self.phase_rad)
        )

    def mean_rate(self) -> float:
        return self.base_rate_per_s  # over whole periods

    def sample(self, rng: np.random.Generator, horizon_s: float) -> tuple[np.ndarray, np.ndarray]:
        lam_max = self.base_rate_per_s * (1 + self.amplitude)
        times = []
        t = _exp(rng, 1 / lam_max)
        while t < horizon_s:
            if rng.random() * lam_max < float(self.rate(t)):
                times.append(t)
            t += _exp(rng, 1 / lam_max)
        arr = np.asarray(times, dtype=float)
        # regime label: which half of the cycle the arrival fell into
        regimes = np.where(self.rate(arr) >= self.base_rate_per_s, "high", "low").astype(object)
        return arr, regimes


ArrivalProcess = Annotated[Poisson | MMPP | Periodic, Field(discriminator="kind")]
