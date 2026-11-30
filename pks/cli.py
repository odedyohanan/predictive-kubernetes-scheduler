"""Command-line entry point: `pks <command>`."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys

from pks.versions import load_versions

# tool -> (version command, regex extracting a version)
TOOLS: dict[str, tuple[list[str], str]] = {
    "docker": (["docker", "version", "--format", "{{.Server.Version}}"], r"(\d+\.\d+\.\d+)"),
    "kwokctl": (["kwokctl", "--version"], r"(v\d+\.\d+\.\d+)"),
    "kubectl": (["kubectl", "version", "--client"], r"(v\d+\.\d+\.\d+)"),
}


def tool_version(cmd: list[str], pattern: str) -> str | None:
    """Return the version reported by a tool, or None if it is missing or not responding."""
    if shutil.which(cmd[0]) is None:
        return None
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout
    except (subprocess.TimeoutExpired, OSError):
        return None
    m = re.search(pattern, out)
    return m.group(1) if m else None


def cmd_doctor(_: argparse.Namespace) -> int:
    """Check local tooling against the pinned versions."""
    v = load_versions()
    print(f"pinned: kubernetes {v.kube}, kwok {v.kwok}, runtime {v.kwok_runtime}")
    ok = True
    for name, (cmd, pattern) in TOOLS.items():
        found = tool_version(cmd, pattern)
        note = ""
        if found is None:
            ok = False
            note = "  <- missing or not running"
        elif name == "kwokctl" and found != v.kwok:
            ok = False
            note = f"  <- expected {v.kwok}"
        print(f"  {name:8s} {found or '-'}{note}")
    print("ok" if ok else "problems found")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pks", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check local tooling against pinned versions").set_defaults(func=cmd_doctor)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
