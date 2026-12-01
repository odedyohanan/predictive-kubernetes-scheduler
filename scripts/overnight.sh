#!/bin/zsh
# Replay the three Phase A scenarios one after another (plus a repeat of `stable` to see run-to-run
# variation of the same trace). ~35 min per run. Start it gently:
#
#   scripts/gentle.sh overnight scripts/overnight.sh
#
# Needs a running cluster (make cluster-up); Prometheus (make infra-up) records the time series alongside.
set -u
cd "${0:A:h}/.."
tag=$(date +%m%d)
for spec in stable bursty periodic; do
  uv run pks trace --scenario scenarios/$spec.yaml --seed 42 > /dev/null
done
for run in stable bursty periodic stable; do
  previous=(results/runs/$run-s42-$tag-*(N/))  # (N/): directories only, empty list if none
  n=${#previous}
  echo "=== $(date +%H:%M:%S) $run (run $((n + 1)))"
  uv run pks replay --trace results/traces/$run-seed42 --run-id "$run-s42-$tag-r$((n + 1))"
  rc=$?
  echo "=== $(date +%H:%M:%S) exit $rc"
done
echo "=== all done $(date +%H:%M:%S)"
