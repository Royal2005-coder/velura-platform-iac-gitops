#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl -n velura-sim "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
k create configmap bankops-mirror --from-file=mirror.py --dry-run=client -o yaml | k apply -f -
job="bankops-mirror-verify-$(date +%s)"
k create -f cron.yaml --dry-run=client -o json | jq --arg name "$job" '
  {apiVersion:"batch/v1",kind:"Job",metadata:{name:$name},spec:.spec.jobTemplate.spec}
  | .spec.ttlSecondsAfterFinished=3600' | k create -f -
# Wait for a terminal condition before reading logs; a new pod may have no logs yet.
k wait "job/$job" --for=jsonpath='{.status.conditions[0].status}'=True --timeout=510s
k logs "job/$job"
k wait "job/$job" --for=condition=complete --timeout=30s
