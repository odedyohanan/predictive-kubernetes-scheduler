# Predictive Kubernetes scheduler

Does predictive load-aware scheduling outperform reactive load-aware scheduling under dynamic workloads?

This repository builds a **reproducible research testbed** for that question, on a laptop. It is also a way to learn
how the Kubernetes scheduler works from the inside.

The idea in one sentence: simulations generate the *workloads* (seeded, replayable traces), while **real Kubernetes
components** make the scheduling decisions.

It is a research project, not a production scheduler.

## Status

**Phase A, step 5 of 8**: the KWOK testbed works (step 2), seeded workload traces can be generated
(step 3), Prometheus + Grafana observe the cluster from outside (step 4), and a saved trace can be replayed
against the real scheduler while every pod's lifecycle and node state is recorded to Parquet (step 5).
Experiment orchestration and dashboards come next.

| Phase | Goal | Status |
|---|---|---|
| A | Testbed: KWOK cluster, real kube-scheduler, seeded workload traces, Prometheus + Grafana, Parquet datasets | in progress |
| B | Baselines: default scheduler and its configurations | planned |
| C | Reactive load-aware scheduling (Trimaran), first custom Score plugin | planned |
| D | Predictive scheduling: forecasting, prediction service, predictive Score plugin | planned |
| E | Comparative evaluation | planned |
| F | Real workloads with kind | planned |
| G | Advanced topics (RL, world models, gang scheduling) | planned |

## Architecture (Phase A)

```
 Experiment layer (Python, host)        Kubernetes testbed (KWOK)            Observability (Docker Compose)
 ───────────────────────────────        ──────────────────────────           ──────────────────────────────
 seeded trace generator      ─────►     kube-apiserver + etcd                 Prometheus
 trace replayer (bare Pods)             real kube-scheduler        ◄──scrape─ kube-state-metrics
 lifecycle recorder (watch)  ◄─────     kwok-controller:                      Grafana
 orchestrator, Parquet export             virtual nodes, lifecycle stages,
                                          synthetic CPU/memory usage
```

What is real and what is synthetic:

| Real Kubernetes behaviour | Synthetic (KWOK) |
|---|---|
| API server, scheduling queue, filtering, scoring, binding | Nodes (no kubelet, no containers) |
| Scheduling latency, pending and unschedulable pods | Pod lifecycle timing (completes after a given duration) |
| Request-based allocation and placement | CPU and memory *usage* (from the trace, via annotations) |

Synthetic usage is never presented as a hardware measurement. In KWOK an overloaded node does not slow its pods
down, so completion time, CPU throttling and SLO violations need real workloads (Phase F, kind).

## Requirements

- macOS on Apple Silicon (arm64). Linux should work but is not tested.
- A Docker-compatible runtime. Developed with [Colima](https://github.com/abiosoft/colima)
  (`colima start --cpu 6 --memory 12 --vm-type vz`).
- [kwokctl](https://kwok.sigs.k8s.io/), kubectl, [uv](https://docs.astral.sh/uv/), GNU make.

Pinned versions live in [`infrastructure/versions.env`](infrastructure/versions.env). Kubernetes is pinned to 1.35 so
that the control plane matches the scheduler-plugins release used in Phase C.

## Quick start

```bash
brew install colima docker docker-compose kwok uv
colima start --cpu 6 --memory 12 --vm-type vz
make setup      # create the virtualenv from uv.lock
make doctor     # check tool versions against the pins
make test       # unit tests

make cluster-up                 # KWOK cluster + 12 virtual nodes (scenarios/topologies/small.yaml)
make cluster-status             # nodes, lifecycle stages, usage model, metrics
make test-integration           # checks the testbed behaves as the experiment layer assumes
make cluster-down

make trace SCENARIO=scenarios/bursty.yaml SEED=42   # -> results/traces/bursty-seed42/

make infra-up                   # Prometheus http://127.0.0.1:9090, Grafana http://127.0.0.1:3000
make infra-status

make trace SCENARIO=scenarios/smoke.yaml SEED=1
uv run pks replay --trace results/traces/smoke-seed1      # ~2 min -> results/runs/<run-id>/
```

Long runs go through `scripts/gentle.sh` (background QoS on the efficiency cores, own process group;
stop with `scripts/stop.sh`), e.g. `scripts/gentle.sh overnight scripts/overnight.sh`.

Run `make help` for all targets. Experiment targets arrive in later Phase A steps.

Behind a TLS-inspecting corporate proxy, Docker inside the Colima VM may reject `registry.k8s.io` (used by
the optional kube-state-metrics, `make infra-up KSM=1`) until the proxy's root CA is trusted in the VM.

## Testbed through KubeREP (experimental)

The Phase A testbed is moving to [KubeREP](https://github.com/odedyohanan/kuberep), a separate tool that
creates local Kubernetes environments and replays workloads. PKS keeps the trace generator; KubeREP owns
the cluster, the replay and the recorded dataset. The recipe is in `.kuberep/` (profile `pks-phase-a`:
12 KWOK nodes, Kubernetes v1.35.7, scheduler client QPS 5000/burst 10000, recorder), and `pks.workload.kuberep_workload` writes a trace as a
KubeREP workload file.

```bash
uv pip install -e <path to kuberep>[datasets]
make smoke-kuberep            # ~2 min, creates and removes its own cluster
```

The run's `dataset/` holds the trace columns too: `jobs.parquet` (requests, limits, usage profiles,
`source_regime`) and `pod_usage.parquet` (the usage model's true value per running pod at each node
sample), so analysis does not need the trace file.

PKS's own testbed (`make cluster-up`, `pks replay`) stays until the KubeREP path covers it.

## Learning notes

Short notes written while building, about how the pieces work:

- [01 — The KWOK testbed: what is real, what is simulated](docs/learning/01-kwok-testbed.md)
- [02 — Workload traces: seeded, persisted, replayable](docs/learning/02-workload-traces.md)
- [03 — Observing the cluster from outside](docs/learning/03-observability.md)
- [04 — Replaying a trace and recording what the scheduler did](docs/learning/04-replay-and-recording.md)

## Repository layout

```
infrastructure/   pinned versions, KWOK configs (stages, usage model, metrics, scheduler config)
scenarios/        experiment definitions and cluster topologies (YAML)
docs/learning/    notes on Kubernetes scheduling internals
pks/              Python package: workload generation, testbed, runtime, datasets
scripts/          gentle.sh / stop.sh for long runs, overnight.sh batch of replays
tests/            unit/, integration/ (needs a cluster), smoke/ (end to end)
```

## Related projects

This builds on the author's earlier simulator-based work on scheduling with RL and learned world models:
[priority-scheduler](https://github.com/odedyohanan/priority-scheduler),
[predictive-infrastructure-scheduler](https://github.com/odedyohanan/predictive-infrastructure-scheduler) and
[pis-cf-models-integration](https://github.com/odedyohanan/pis-cf-models-integration).

## License

MIT, see [LICENSE](LICENSE).
