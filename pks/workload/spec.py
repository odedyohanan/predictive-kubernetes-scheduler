"""Scenario specification: what a workload trace is generated from (loaded from scenarios/*.yaml)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from pks.workload.arrivals import ArrivalProcess
from pks.workload.distributions import Constant, Distribution


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProfileWeights(_Model):
    constant: float = Field(default=1.0, ge=0)
    ramp: float = Field(default=0.0, ge=0)
    square: float = Field(default=0.0, ge=0)

    @model_validator(mode="after")
    def _positive(self):
        if self.constant + self.ramp + self.square <= 0:
            raise ValueError("profile weights must have a positive sum")
        return self


class ResourceUsageSpec(_Model):
    """How actual usage of one resource relates to its request.

    ratio: usage level / request. Values below 1 model over-requesting, above 1 under-requesting.
    Profiles (see pks.workload.usage):
      constant: usage = request * ratio
      ramp:     from request * ratio * ramp_start_factor to request * ratio over ramp_fraction * duration
      square:   base = request * ratio, peak = base * burst_factor, cycle square_period_s, "on" duty fraction
    """

    ratio: Distribution
    profiles: ProfileWeights = ProfileWeights()
    ramp_start_factor: Distribution = Constant(value=0.2)
    ramp_fraction: Distribution = Constant(value=0.5)
    burst_factor: Distribution = Constant(value=2.0)
    square_period_s: Distribution = Constant(value=60)
    square_duty: Distribution = Constant(value=0.25)


class WorkloadClass(_Model):
    name: str = Field(min_length=1)
    weight: float = Field(gt=0)
    priority_class: str | None = None
    cpu_request_m: Distribution
    mem_request_mi: Distribution
    # limit = request * factor; None = no limit set
    cpu_limit_factor: float | None = Field(default=None, ge=1)
    mem_limit_factor: float | None = Field(default=None, ge=1)
    duration_s: Distribution
    cpu_usage: ResourceUsageSpec
    mem_usage: ResourceUsageSpec
    # Gaussian-copula correlation between the CPU and memory usage ratios of the same workload
    usage_correlation: float = Field(default=0.0, ge=-1, le=1)


class ScenarioSpec(_Model):
    name: str = Field(min_length=1)
    description: str = ""
    horizon_s: float = Field(gt=0, description="arrivals are generated in [0, horizon_s) trace seconds")
    arrivals: ArrivalProcess
    classes: list[WorkloadClass] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_classes(self):
        names = [c.name for c in self.classes]
        if len(names) != len(set(names)):
            raise ValueError(f"duplicate workload class names: {names}")
        return self


def load_scenario(path: Path) -> ScenarioSpec:
    return ScenarioSpec.model_validate(yaml.safe_load(path.read_text()))
