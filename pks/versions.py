"""Pinned versions, read from infrastructure/versions.env (the single source of truth)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
VERSIONS_FILE = REPO_ROOT / "infrastructure" / "versions.env"


def parse_env(text: str) -> dict[str, str]:
    """Parse simple KEY=VALUE lines. Blank lines and '#' comments are ignored; values are not expanded."""
    out: dict[str, str] = {}
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"line {lineno}: expected KEY=VALUE, got {raw!r}")
        key, value = line.split("=", 1)
        key = key.strip()
        if not key.isidentifier():
            raise ValueError(f"line {lineno}: invalid key {key!r}")
        out[key] = value.strip().strip('"').strip("'")
    return out


@dataclass(frozen=True)
class Versions:
    kube: str
    kwok: str
    cluster_name: str
    kwok_runtime: str

    @property
    def kube_minor(self) -> str:
        """'v1.35.7' -> '1.35'."""
        major, minor, *_ = self.kube.lstrip("v").split(".")
        return f"{major}.{minor}"


def load_versions(path: Path = VERSIONS_FILE) -> Versions:
    env = parse_env(path.read_text())
    try:
        return Versions(
            kube=env["KUBE_VERSION"],
            kwok=env["KWOK_VERSION"],
            cluster_name=env["CLUSTER_NAME"],
            kwok_runtime=env["KWOK_RUNTIME"],
        )
    except KeyError as e:
        raise ValueError(f"{path.name}: missing required key {e.args[0]}") from None
