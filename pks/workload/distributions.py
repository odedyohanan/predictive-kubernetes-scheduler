"""Parametric distributions for workload attributes.

Every distribution is sampled by inverse transform: ppf(U) with U ~ Uniform(0, 1) from `rng.random()`.
Two reasons:
- Reproducibility: numpy guarantees the bit stream of `Generator.random()` for a given seed, while the
  algorithms behind helpers like `Generator.lognormal` may change between numpy versions.
- Correlation: a Gaussian copula only needs ppf (see `correlated_uniforms`).
"""

from __future__ import annotations

import math
from statistics import NormalDist
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

_STD_NORMAL = NormalDist()
_norm_ppf = np.vectorize(_STD_NORMAL.inv_cdf, otypes=[float])
_norm_cdf = np.vectorize(_STD_NORMAL.cdf, otypes=[float])
_EPS = 1e-12


class _Base(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    clip_min: float | None = None
    clip_max: float | None = None
    round_to: float | None = Field(default=None, gt=0, description="round samples to a multiple of this")

    @model_validator(mode="after")
    def _check_clip(self):
        if self.clip_min is not None and self.clip_max is not None and self.clip_min > self.clip_max:
            raise ValueError("clip_min must be <= clip_max")
        return self

    def _raw_ppf(self, u: np.ndarray) -> np.ndarray:  # pragma: no cover - abstract
        raise NotImplementedError

    def ppf(self, u: np.ndarray) -> np.ndarray:
        """Inverse CDF, then rounding and clipping (in that order, so clip bounds are respected exactly)."""
        u = np.clip(np.asarray(u, dtype=float), _EPS, 1 - _EPS)
        x = self._raw_ppf(u)
        if self.round_to is not None:
            x = np.round(x / self.round_to) * self.round_to
        if self.clip_min is not None or self.clip_max is not None:
            x = np.clip(x, self.clip_min, self.clip_max)
        return x

    def sample(self, rng: np.random.Generator, n: int) -> np.ndarray:
        return self.ppf(rng.random(n))


class Constant(_Base):
    kind: Literal["constant"] = "constant"
    value: float

    def _raw_ppf(self, u):
        return np.full_like(u, self.value)


class Uniform(_Base):
    kind: Literal["uniform"] = "uniform"
    low: float
    high: float

    @model_validator(mode="after")
    def _order(self):
        if self.low > self.high:
            raise ValueError("uniform: low must be <= high")
        return self

    def _raw_ppf(self, u):
        return self.low + (self.high - self.low) * u


class LogNormal(_Base):
    """Parameterised by the median (= exp(mu)) and sigma of the underlying normal; intuitive for sizes."""

    kind: Literal["lognormal"] = "lognormal"
    median: float = Field(gt=0)
    sigma: float = Field(ge=0)

    def _raw_ppf(self, u):
        return self.median * np.exp(self.sigma * _norm_ppf(u))


class Exponential(_Base):
    kind: Literal["exponential"] = "exponential"
    mean: float = Field(gt=0)

    def _raw_ppf(self, u):
        return -self.mean * np.log1p(-u)


class Choice(_Base):
    kind: Literal["choice"] = "choice"
    values: list[float] = Field(min_length=1)
    weights: list[float] | None = None

    @model_validator(mode="after")
    def _weights(self):
        if self.weights is not None:
            if len(self.weights) != len(self.values):
                raise ValueError("choice: weights and values must have the same length")
            if any(w < 0 for w in self.weights) or sum(self.weights) <= 0:
                raise ValueError("choice: weights must be non-negative with a positive sum")
        return self

    def _raw_ppf(self, u):
        w = np.asarray(self.weights if self.weights is not None else [1.0] * len(self.values), dtype=float)
        cdf = np.cumsum(w / w.sum())
        idx = np.minimum(np.searchsorted(cdf, u, side="right"), len(self.values) - 1)
        return np.asarray(self.values, dtype=float)[idx]


Distribution = Annotated[Constant | Uniform | LogNormal | Exponential | Choice, Field(discriminator="kind")]


def correlated_uniforms(rng: np.random.Generator, n: int, rho: float) -> tuple[np.ndarray, np.ndarray]:
    """Two Uniform(0,1) vectors whose dependence is a Gaussian copula with correlation rho.

    Feed each into a distribution's ppf to get correlated samples with arbitrary marginals.
    """
    if not -1.0 <= rho <= 1.0:
        raise ValueError("rho must be in [-1, 1]")
    u1, u2 = rng.random(n), rng.random(n)
    z1 = _norm_ppf(np.clip(u1, _EPS, 1 - _EPS))
    z2 = _norm_ppf(np.clip(u2, _EPS, 1 - _EPS))
    z2c = rho * z1 + math.sqrt(1.0 - rho * rho) * z2
    return u1, _norm_cdf(z2c)
