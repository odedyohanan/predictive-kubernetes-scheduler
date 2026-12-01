# 04 — Replaying a trace and recording what the scheduler did

Notes from Phase A step 5.

```bash
make trace SCENARIO=scenarios/smoke.yaml SEED=1
uv run pks replay --trace results/traces/smoke-seed1          # ~2 minutes
# long runs, gently (background QoS, own process group):
scripts/gentle.sh overnight scripts/overnight.sh              # stop: scripts/stop.sh
```

## What happens during a replay

1. A fresh namespace `pks-run-<run-id>` is created. Everything of this run lives there and is deleted at
   the end.
2. Two watch threads start before the first pod: one on the run's pods, one on its Events.
3. The **replayer** sleeps until each workload's `arrival_s` and creates its pod. Requests and limits come
   from the trace, the KWOK annotations give duration and usage, and labels carry run id, workload id and
   class. Creates go through a small thread pool, so a slow API call does not delay the next arrival.
4. The **node sampler** records each node's allocatable capacity and the resources requested by the run's
   pods on it, every 5 s.
5. After the last arrival, the session waits until every pod is Succeeded (or a deadline passes), then
   writes the tables and deletes the namespace.

## The lifecycle of one pod, as recorded

```
created ──(scheduler: filter, score, bind)──► scheduled ──(kwok pod-ready)──► running ──(kwok pod-complete-trace, duration_s)──► succeeded
   │                                              │                              │                                                  │
 creationTimestamp                     PodScheduled condition              status.startTime                           containerStatuses[].terminated.finishedAt
```

Each transition is stored with two clocks:
- `t_api`: the Kubernetes timestamp, which has **1 second resolution**. Fine for "which minute", useless for
  scheduling latency, which is typically a few milliseconds here.
- `t_local`: when the recorder *saw* the change, in seconds since the run started (monotonic clock). It
  includes watch delivery latency (milliseconds), but is precise enough for pending times.

First smoke replay (44 pods): measured running time matched the trace duration within 3–21 ms locally
(±1 s via API timestamps). Pods were pending about 4 ms when the cluster had room. Replay lateness was 4–6 ms.

## Why a watch, and why re-list

A watch streams changes from a `resourceVersion` onward. It can break (timeouts, `410 Gone` when the
version is too old). The loop then lists everything again and resumes watching. After each re-list, the
recorder compares the full set with what it knew, so a pod deleted during a gap is still recorded. The
state machine only records the *first* time it sees each stage. If a gap swallowed "running" and the next
observation is already "succeeded", both are recorded at that moment (tested).

## Output tables (results/runs/<run-id>/)

| File | One row per | Source |
|---|---|---|
| `submissions.parquet` | pod: planned vs actual submit time, create latency, errors | replayer |
| `pod_lifecycle.parquet` | pod × stage: `t_api`, `t_local`, node, reason | observed Kubernetes |
| `scheduling_failures.parquet` | FailedScheduling event: message, count | observed Kubernetes |
| `node_state.parquet` | node × 5 s: allocatable, requested, pod count | observed Kubernetes |
| `scheduling_decisions.parquet` | workload: node, pending time, phase times, failure count | derived |
| `run.yaml` | run: trace hash, wall-clock start (for joining with Prometheus), summary | — |

## Things worth noticing in the data

- With room available, the default scheduler places pods within milliseconds. Pending time only grows when
  the *requests* no longer fit. Then `FailedScheduling` events appear ("0/12 nodes are available: N
  Insufficient cpu"), and pods wait in the `unschedulable` queue until a completion frees space.
- `node_state` shows requested ≤ allocatable on every node, always. The scheduler never overcommits
  requests. Synthetic *usage* can still exceed capacity, and that gap is the subject of later phases.
- With LeastAllocated scoring, the large nodes fill first, because they have the largest free fraction.

## First full runs (seed 42, 20 min each, small topology: 12 nodes, 88 CPU)

| Run | Pods | Peak requested CPU | Pods that waited > 1 s | Longest wait |
|---|---|---|---|---|
| stable r1 | 537 | 92% | 8 | 33 s |
| stable r2 (same trace) | 537 | 90% | 3 | 117 s |
| periodic | 554 | 96% | 13 | 37 s |
| bursty | 619 | 99% | 121 | 287 s |

All runs complete, no create errors, measured running time within 150 ms of the trace duration.

- **Bursts, not average load, cause waiting.** All three scenarios request roughly the same average CPU, but only
  the bursty one queues seriously: during a 40 s burst, arrivals outpace completions and pods sit in the
  unschedulable queue with `0/12 nodes are available: 12 Insufficient cpu` until something finishes.
- **The same trace does not give the same placement.** Between the two stable runs only 14% of pods landed on
  the same node. When several nodes get the same score, the scheduler picks one of them at random, and
  small timing differences change which pods are still running when the next one arrives. Repeated
  runs and distributions are needed, not single runs.
- **Background QoS adds replay jitter.** These runs were started through `scripts/gentle.sh`, which uses
  `taskpolicy -b`. macOS then lets the process's timers fire late to save power (up to about 200 ms): replay
  lateness was spread over 0–200 ms (p50 ≈ 170 ms), against 4–6 ms for a foreground run. Create latency
  (~17 ms) was unchanged. The jitter is recorded per pod in `submissions.parquet`, so it is visible.
