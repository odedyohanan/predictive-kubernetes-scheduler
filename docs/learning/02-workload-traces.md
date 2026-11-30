# 02 — Workload traces: seeded, persisted, replayable

Notes from Phase A step 3.

## Why a trace and not just a seed

An experiment compares schedulers on **the same workload**. Regenerating from a seed would work only as
long as the generator code never changes. Instead, `pks trace` writes the workload to disk once:

```bash
make trace SCENARIO=scenarios/bursty.yaml SEED=42
# results/traces/bursty-seed42/trace.parquet   one row per workload
# results/traces/bursty-seed42/trace.yaml      scenario, seed, generator version, content hash
```

Every experiment replays a saved trace, and records its hash. The hash is computed from a canonical text
rendering of the rows, not from Parquet bytes, so it doesn't change with the pyarrow version.
`Trace.load` refuses a file whose content no longer matches its hash.

Same trace does **not** mean same schedule. The scheduler, controllers and kwok all run asynchronously, so
two replays of one trace can bind pods differently. Reproducibility is guaranteed for the *input*;
outcomes are compared across repetitions.

## What a workload row contains

| Group | Columns | Seen by the scheduler? |
|---|---|---|
| Arrival | `arrival_s` | yes, as the moment the pod appears |
| Requests and limits | `cpu_request_m`, `mem_request_mi`, `cpu_limit_m`, `mem_limit_mi` | **yes**, this is all it scores on |
| Running time | `duration_s` | no (kwok uses it to complete the pod) |
| Synthetic usage | `cpu_profile`, `cpu_base`, `cpu_peak`, `cpu_period_s`, `cpu_on_s` (and `mem_*`) | no (kwok turns it into metrics) |
| Ground truth | `regime`, `workload_class` | no (analysis only) |

The split between requests and usage is the point. The ratio usage/request is drawn per workload. "Service"
pods over-request CPU (median ratio 0.6) but can burst to 1.5–3× in square waves. "Batch" pods use close
to their request (median 0.9) and often ramp up. A scheduler that only sees requests will place pods that
together *use* more or less than the node has, even though the requests fit.

## Arrival processes

| Scenario | Process | What is predictable |
|---|---|---|
| `stable` | Poisson, constant rate | only the mean. Gaps are memoryless |
| `bursty` | 2-state Markov-modulated Poisson (calm ↔ burst) | burst *onset* is random. Once a burst runs, it tends to continue (mean 40 s) |
| `periodic` | sine-wave rate, sampled by thinning | the cycle. A forecaster can learn the 400 s period |

All three share the same workload mix and roughly the same mean load (60–73 requested cores on the
88-CPU small topology, by Little's law: concurrent demand ≈ arrival rate × mean(request × duration)). So
differences between scenarios come from *when* work arrives, not *what* arrives.

The `stable` scenario is the important control: if a predictive scheduler "wins" there, it is exploiting
something other than temporal patterns.

## Reproducibility details worth knowing

- **One random stream per concern.** `SeedSequence(seed).spawn(...)` gives separate generators for arrivals,
  class assignment, requests, durations and usage. Changing the usage model leaves arrival times and requests
  bit-identical (tested).
- **Inverse-transform sampling only.** Every draw is `ppf(rng.random())`. numpy guarantees the
  `random()` stream for a seed, but not the algorithms behind `rng.lognormal` and friends.
- **Correlated usage** (a service that uses more CPU tends to use more memory) uses a Gaussian copula:
  draw correlated normals, map them to uniforms, then through each marginal's ppf.
- **A golden-hash test** fails if the generator's output changes. That is intentional: bump
  `GENERATOR_VERSION` when changing it on purpose.

## Try it

```bash
make trace SCENARIO=scenarios/periodic.yaml SEED=1
uv run pks trace-info results/traces/periodic-seed1
uv run python -c "import pandas as pd; df = pd.read_parquet('results/traces/periodic-seed1/trace.parquet'); print(df.groupby(df.arrival_s // 100).size())"
```

The last command shows arrivals per 100 s bucket. The 400 s cycle is visible directly.
