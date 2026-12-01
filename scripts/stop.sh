#!/bin/zsh
# Stop every long job started with scripts/gentle.sh, including child processes:
# each job runs in its own process group (pgid = the pid in logs/<name>.pid), and the whole group is killed.
# Pods left in the cluster are removed with the run namespace on the next replay or by `make cluster-down`.
setopt null_glob
stopped=0
for f in logs/*.pid; do
  pid=$(cat "$f")
  if kill -0 -- -$pid 2>/dev/null; then
    kill -TERM -- -$pid 2>/dev/null && echo "stopped $(basename "$f" .pid) (process group $pid)" && stopped=1
    sleep 1
    kill -KILL -- -$pid 2>/dev/null || true
  fi
  rm -f "$f"
done
[ $stopped = 1 ] || echo "nothing running"
