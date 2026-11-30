"""Synthetic usage profiles.

Python twin of the CEL expressions in infrastructure/kwok/metrics/usage-from-profile.yaml. The same
parameters are written to pod annotations (evaluated live by KWOK) and kept in the trace, so ground-truth
usage can be recomputed offline without depending on scrape timing.

Units: CPU in millicores, memory in MiB. t = seconds since the pod's creationTimestamp.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pks.annotations import usage_key

ProfileKind = Literal["constant", "ramp", "square"]


class UsageProfile(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: ProfileKind = "constant"
    base: float = Field(ge=0)
    peak: float = Field(default=0, ge=0)
    period_s: int = Field(default=1, ge=1)
    on_s: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> UsageProfile:
        if self.kind == "square" and self.on_s > self.period_s:
            raise ValueError("square profile: on_s must be <= period_s")
        return self

    def value_at(self, t: float) -> float:
        """Usage at pod age t seconds (same arithmetic as the CEL expression)."""
        if self.kind == "ramp":
            frac = t / self.period_s if t < self.period_s else 1.0
            return self.base + (self.peak - self.base) * frac
        if self.kind == "square":
            # CEL: int(t) % period < on   (int() truncates; t >= 0 so floor == trunc)
            return self.peak if (math.floor(t) % self.period_s) < self.on_s else self.base
        return self.base

    def annotations(self, resource: Literal["cpu", "mem"]) -> dict[str, str]:
        """All five annotations for one resource (the CEL expression relies on all of them being present)."""
        return {
            usage_key(resource, "profile"): self.kind,
            usage_key(resource, "base"): _num(self.base),
            usage_key(resource, "peak"): _num(self.peak),
            usage_key(resource, "period-s"): str(self.period_s),
            usage_key(resource, "on-s"): str(self.on_s),
        }


def _num(x: float) -> str:
    """Compact decimal string that CEL's double() parses (no exponent notation)."""
    s = f"{x:.6f}".rstrip("0").rstrip(".")
    return s or "0"
