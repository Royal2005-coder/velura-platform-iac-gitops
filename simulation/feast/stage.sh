#!/usr/bin/env bash
set -euo pipefail
exec 9>/tmp/velura-phase.lock
flock -w 600 9
k(){ kubectl -n velura-sim "$@"; }
k apply -f stage.yaml
trap 'k delete pod feast-stage --grace-period=1 --wait=true >/dev/null' EXIT
k wait pod/feast-stage --for=condition=Ready --timeout=90s
k exec feast-stage -- sh -ec 'cd /data; mkdir -p results; rm -rf lib.new; mkdir lib.new'
tar -C "$1" -czf - . | k exec -i feast-stage -- tar xzf - -C /data/lib.new
k exec feast-stage -- sh -ec 'cd /data; test -f lib.new/feast/__init__.py; rm -rf lib; mv lib.new lib'
