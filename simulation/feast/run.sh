#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ${1:-} != --locked ]]; then
  exec flock -w 600 /tmp/velura-phase.lock bash run.sh --locked
fi
k(){ kubectl -n velura-sim "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
u=../../../card-fraud-platform
[[ $(git -C "$u" rev-parse HEAD) == 7d98a161de54e34230b429293e6a4315e0c8ed3f ]]
git -C "$u" diff --quiet HEAD -- ml/feature_repo/fraud_features.py
source_job=$(k get job -o json | jq -er '[.items[] | select(.status.succeeded==1 and (.metadata.name|test("^replay-[0-9]+$")))] | max_by(.metadata.creationTimestamp).metadata.name')
pod=$(k get pod -l "job-name=$source_job" --field-selector=status.phase=Succeeded -o jsonpath='{.items[0].metadata.name}')
metrics=$(k logs "$pod" | tail -1 | jq -ec 'select(.authorizations>=100 and (.day|test("^2026-[0-9]{2}-[0-9]{2}$"))) | {day,authorizations}')
k create configmap feast-run --from-literal=REPLAY_JOB="$source_job" --from-literal=REPLAY_METRICS="$metrics" --dry-run=client -o yaml | k apply -f -
k create configmap feast-code --from-file=feature_store.yaml --from-file=materialize.py --from-file="$u/ml/feature_repo/fraud_features.py" --dry-run=client -o yaml | k apply -f -
job=$(k create -f job.yaml -o name)
trap 'k delete "$job" --ignore-not-found --wait=true --cascade=foreground >/dev/null' EXIT
if ! k wait "$job" --for=condition=Complete --timeout=110s; then
  k logs "$job" -c redis
  k logs "$job" -c feast
  exit 1
fi
k logs "$job" -c feast
