"""Mode-agnostic testbed interface. Deliberately narrow: KWOK and kind differ in how workloads run."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from pks.testbed.topology import Topology


class TestbedError(RuntimeError):
    __test__ = False  # not a pytest test class


class Testbed(Protocol):
    __test__ = False  # not a pytest test class

    name: str

    def exists(self) -> bool: ...
    def create(self) -> None: ...
    def destroy(self) -> None: ...
    def apply_topology(self, topology: Topology) -> None: ...
    def wait_ready(self, timeout_s: int = 120) -> None: ...
    def kubeconfig_path(self) -> Path: ...
    def docker_network(self) -> str | None: ...
