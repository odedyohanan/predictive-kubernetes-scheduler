# 03 — Observing the cluster from outside

Notes from Phase A step 4.

## Why outside the cluster

Prometheus and Grafana run in Docker Compose (`infrastructure/compose.yaml`), not as pods in the cluster:
- metrics survive when the cluster breaks or is deleted (history is kept in a Docker volume);
- they don't use resources of the cluster under test (they still share the laptop);
- every experiment, on any cluster, lands in the same Prometheus.

```bash
make infra-up        # Prometheus http://127.0.0.1:9090, Grafana http://127.0.0.1:3000
make infra-status    # health of every scrape target
make infra-down      # stop (history kept); `uv run pks infra-down --remove-data` deletes it
```

## How Prometheus reaches the cluster

kwokctl puts the control plane on a Docker network `kwok-pks`. Prometheus joins that network and scrapes
the components by container name:

| Job | Target | Auth | What it gives |
|---|---|---|---|
| kube-apiserver | `kwok-pks-kube-apiserver:6443` | client cert; server cert verified against the cluster CA | request rates, latencies, flow control |
| kube-scheduler | `kwok-pks-kube-scheduler:10259` | TLS only (`/metrics` is on the always-allowed path list); self-signed | **scheduling attempts, latency, queue sizes** |
| kube-controller-manager | `kwok-pks-kube-controller-manager:10257` | client cert; self-signed | controller work queues |
| kwok-controller | `kwok-pks-kwok-controller:10247` | none | simulator health |
| kwok-node-metrics | discovered from `kwok-controller:10247/discovery/prometheus` | none | **synthetic** pod and node usage (`pks_*`), one target per node and Metric |

Three lifecycle problems, and what handles them:
1. **The network exists only while a cluster exists**, and is recreated with it. `make cluster-up`
   reconnects Prometheus. `make cluster-down` first disconnects foreign containers: Docker refuses to delete a
   network that still has containers attached (found the hard way).
2. **Certificates change with every cluster.** The cluster's `pki` directory is deleted and recreated, so
   mounting it directly would leave Prometheus looking at a deleted directory. The credentials are copied
   into `.pks/cluster/` (gitignored, never deleted), and Prometheus re-reads them.
3. **Prometheus TLS reload quirk:** with a client certificate but no `ca_file`, Prometheus fails after the
   certificate files change ("unable to use specified CA cert: none configured"). Every TLS job sets
   `ca_file`, even where verification is skipped.

## Scheduler metrics worth knowing

| Metric | Type | Meaning |
|---|---|---|
| `scheduler_schedule_attempts_total{result}` | counter | attempts by outcome: `scheduled`, `unschedulable`, `error` |
| `scheduler_pending_pods{queue}` | gauge | pods waiting in `active`, `backoff`, `unschedulable`, `gated` |
| `scheduler_scheduling_attempt_duration_seconds` | histogram | one attempt: filter + score + bind |
| `scheduler_pod_scheduling_sli_duration_seconds` | histogram | creation to bound, including time in the queue |
| `scheduler_framework_extension_point_duration_seconds{extension_point}` | histogram | time per extension point (Filter, Score, ...) |
| `scheduler_unschedulable_pods{plugin}` | gauge | which plugin rejected the pending pods |

Example queries:

```promql
sum by (queue) (scheduler_pending_pods)
rate(scheduler_schedule_attempts_total[1m])
histogram_quantile(0.99, sum by (le) (rate(scheduler_pod_scheduling_sli_duration_seconds_bucket[1m])))
sum by (node) (pks_pod_cpu_usage_cores)          # synthetic usage per node
```

## What Prometheus is not used for

Scrapes every 5 s are too coarse for per-pod decisions, and API timestamps have 1 s resolution. The dataset's
record of *which pod went where, when* comes from watching the Kubernetes API directly (step 5). Prometheus
supplies the time series around it.

## kube-state-metrics (optional)

kube-state-metrics turns Kubernetes objects into metrics: pod phase, requests per pod, node allocatable.
It is in the Compose file behind a profile (`make infra-up KSM=1`). Its image is on `registry.k8s.io`. Behind
a TLS-inspecting corporate proxy, Docker inside the Colima VM rejects that registry until the proxy's root
CA is trusted inside the VM. Docker Hub images (Prometheus, Grafana) were not affected.
