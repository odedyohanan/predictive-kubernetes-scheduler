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


DEFAULT_TOPOLOGY = "scenarios/topologies/small.yaml"


def cmd_cluster_up(args: argparse.Namespace) -> int:
    from pks.testbed.kwok import KwokTestbed
    from pks.testbed.topology import load_topology
    from pks.versions import REPO_ROOT

    topology = load_topology(REPO_ROOT / args.topology)
    tb = KwokTestbed()
    if args.recreate:
        tb.destroy()
    print(f"creating KWOK cluster {tb.name!r} (kubernetes {tb.versions.kube}) ...")
    tb.create()
    print(f"applying topology {args.topology}: {topology.node_count} nodes")
    tb.apply_topology(topology)
    tb.wait_ready()
    print(f"ready. kubectl --context {tb.context} get nodes")
    return 0


def cmd_cluster_down(_: argparse.Namespace) -> int:
    from pks.testbed.kwok import KwokTestbed

    tb = KwokTestbed()
    tb.destroy()
    print(f"cluster {tb.name!r} deleted (or did not exist)")
    return 0


def cmd_cluster_status(_: argparse.Namespace) -> int:
    from pks.testbed.kwok import KwokTestbed

    tb = KwokTestbed()
    if not tb.exists():
        print(f"cluster {tb.name!r} does not exist")
        return 1
    print(tb.kubectl("get", "nodes", "-L", "pks.sim/node-group"))
    print(tb.kubectl("get", "stages,clusterresourceusages,metrics"))
    return 0


def cmd_trace(args: argparse.Namespace) -> int:
    from pathlib import Path

    from pks.versions import REPO_ROOT
    from pks.workload.generator import generate_trace
    from pks.workload.spec import load_scenario

    spec = load_scenario(REPO_ROOT / args.scenario)
    trace = generate_trace(spec, args.seed)
    out = Path(args.out) if args.out else REPO_ROOT / "results" / "traces" / f"{spec.name}-seed{args.seed}"
    trace.save(out)
    _print_trace(trace)
    print(f"saved to {out.relative_to(REPO_ROOT) if out.is_relative_to(REPO_ROOT) else out.name}/")
    return 0


def cmd_trace_info(args: argparse.Namespace) -> int:
    from pathlib import Path

    from pks.workload.trace import Trace

    _print_trace(Trace.load(Path(args.directory)))
    return 0


def _print_trace(trace) -> None:
    import yaml

    print(f"scenario {trace.spec.name!r}, seed {trace.seed}, {len(trace)} workloads")
    print(f"trace hash {trace.hash}")
    print(yaml.safe_dump(trace.summary(), sort_keys=False).rstrip())


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pks", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check local tooling against pinned versions").set_defaults(func=cmd_doctor)

    up = sub.add_parser("cluster-up", help="create the KWOK cluster and its virtual nodes")
    up.add_argument("--topology", default=DEFAULT_TOPOLOGY, help="topology YAML, relative to the repo root")
    up.add_argument("--recreate", action="store_true", help="delete an existing cluster first")
    up.set_defaults(func=cmd_cluster_up)
    sub.add_parser("cluster-down", help="delete the KWOK cluster").set_defaults(func=cmd_cluster_down)
    sub.add_parser("cluster-status", help="show nodes and KWOK configs").set_defaults(func=cmd_cluster_status)

    tr = sub.add_parser("trace", help="generate and save a seeded workload trace from a scenario")
    tr.add_argument("--scenario", required=True, help="scenario YAML, relative to the repo root")
    tr.add_argument("--seed", type=int, required=True)
    tr.add_argument("--out", help="output directory (default results/traces/<scenario>-seed<seed>)")
    tr.set_defaults(func=cmd_trace)
    ti = sub.add_parser("trace-info", help="verify and summarise a saved trace")
    ti.add_argument("directory")
    ti.set_defaults(func=cmd_trace_info)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
