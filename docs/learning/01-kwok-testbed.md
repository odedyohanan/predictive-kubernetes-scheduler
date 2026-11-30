# 01 — The KWOK testbed: what is real, what is simulated

Notes from Phase A step 2. Versions: Kubernetes 1.35.7, kwok 0.8.0.

## What `make cluster-up` starts

`kwokctl create cluster` runs one container per control-plane component on a docker network called
`kwok-<cluster>`:

| Container | Real or simulated | Role |
|---|---|---|
| etcd | real | stores every object |
| kube-apiserver | real | the API that we, the scheduler and controllers talk to |
| kube-controller-manager | real | namespaces, garbage collection, node lifecycle (taints on NotReady nodes) |
| **kube-scheduler** | **real** | picks a node for every pending pod, the subject of this project |
| kwok-controller | simulator | pretends to be the kubelet of every fake node |

There are no kubelets and no containers. A "node" is just a Node object. kwok-controller watches pods that
the scheduler bound to its nodes and writes their status as if containers ran.

## Stages: how kwok fakes a lifecycle

A **Stage** is a rule: "when an object matches this selector, wait this long, then patch its status like
this." Stages are plain CRDs, so you can see them in the cluster:

```bash
kubectl --context kwok-pks get stages
```

The project owns all six stages (`infrastructure/kwok/stages/`). Once the Stage CRD is enabled, kwokctl
loads none of its defaults.

| Stage | Matches | Effect |
|---|---|---|
| node-initialize | Node not Ready | sets Ready, addresses, nodeInfo |
| node-heartbeat-with-lease | Ready node | refreshes conditions (node liveness comes from Leases) |
| node-not-ready | Node labelled `node-not-ready.stage.kwok.x-k8s.io=true` | sets Ready=False (failure injection) |
| pod-ready | scheduled Pending pod | Running + Ready, fake pod IP |
| **pod-complete-trace** | Running pod with `pks.sim/duration` | Succeeded after exactly that duration |
| pod-delete | pod with deletionTimestamp | removes it |

Lessons learned:
- kwok's default `pod-complete` only completes pods owned by a **Job**, and does so immediately. Bare pods
  run forever. So we wrote `pod-complete-trace`.
- A stage's `jitterDuration` is an **upper bound**, not something added on top. With a delay but no jitter,
  the delay is exact. With a jitter smaller than the delay, the jitter wins. We use no jitter at all.
  kwok's randomness is unseeded, and all randomness must come from the seeded trace.
- The delay starts when the stage *matches* (after the pod became Running), so `pks.sim/duration` is the
  pod's **running** time. Pending time comes on top and is decided by the scheduler.

## Synthetic usage: requests are not usage

The scheduler only ever looks at **requests** (`spec.containers[].resources.requests`). Actual usage is a
separate, synthetic signal:

- `ClusterResourceUsage` (`infrastructure/kwok/metrics/usage-from-profile.yaml`) computes each pod's CPU and
  memory with a CEL expression over the pod's annotations and its age (`pod.SinceSecond()`). Profiles:
  constant, ramp, square wave.
- `Metric` objects expose it as Prometheus text at `/metrics/nodes/<node>/metrics/...` on kwok-controller.
  `pks-usage.yaml` has instantaneous gauges (`pks_pod_cpu_usage_cores`, `pks_node_cpu_usage_cores`, ...).
  `metrics-resource.yaml` is the kubelet-shaped endpoint that metrics-server understands (needed for
  Trimaran in Phase C).

Example from the integration test: a pod requests `100m` CPU but its usage profile says 1500m. The scheduler
places it as a 100m pod; the node's synthetic usage goes up by 1.5 cores. That gap between what the
scheduler sees and what the node "feels" is exactly what load-aware and predictive scheduling try to close.

Caveats:
- `pod.SinceSecond()` counts from the pod's **creationTimestamp**, so time spent Pending shifts the profile.
- kwok's cumulative CPU counters (`*_cpu_usage_seconds_total`) are integrated lazily at scrape time. The
  first sample is 0, and per-pod counters looked unreliable in our probe. We use gauges.
- A pod's series appears only once kwok has started "running" it, shortly after binding.
- Nothing here has consequences: an overloaded node does not slow its pods down. That needs real containers
  (kind, Phase F).

## The scheduler configuration

`infrastructure/kwok/scheduler-config.yaml` is the default scheduler made explicit. One non-default
setting: `clientConnection.qps/burst`. When kube-scheduler gets a `--config` file it ignores the
`--kube-api-qps` flags, and its default client limit (50 QPS, burst 100) would throttle binding during bursts.
That would show up as scheduling latency that has nothing to do with scheduling.

## Try it

```bash
make cluster-up
kubectl --context kwok-pks get nodes -L pks.sim/node-group
kubectl --context kwok-pks run demo --image=busybox --annotations=pks.sim/duration=30s
kubectl --context kwok-pks get pod demo -w        # Pending -> Running -> Succeeded after 30 s
kubectl --context kwok-pks get events --field-selector reason=Scheduled
make cluster-down
```

On an empty cluster the demo pod lands on a `large-*` node. The default `NodeResourcesFit` scoring strategy is
`LeastAllocated`: it prefers the node with the largest *fraction* of free requested capacity. The 16-CPU nodes
win until enough pods have landed on them. The scheduler does not look at synthetic usage at all.
