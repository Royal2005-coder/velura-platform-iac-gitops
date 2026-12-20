#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
exec 9>/tmp/velura-phase.lock
flock -w 600 9
minute=$((10#$(date +%M)))
if ((minute < 11 || minute > 40)); then
  echo 'Training runs only between :11 and :40, clear of the hourly replay' >&2
  exit 75
fi
k(){ kubectl -n velura-sim "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
u=../../../card-fraud-platform
revision=$(git -C "$u" rev-parse HEAD)
[[ $revision == 7d98a161de54e34230b429293e6a4315e0c8ed3f ]]
git -C "$u" diff --quiet HEAD -- ml/feature_repo/fraud_features.py ml/fraud_ml/{__init__,evaluate,profile}.py
replay=$(k get job -o json | jq -er '[.items[] | select(.status.succeeded==1 and (.metadata.name|test("^replay-[0-9]+$")))] | max_by(.metadata.creationTimestamp).metadata.name')
verified="$HOME/.local/state/velura-observe/champion"
if [[ -f $verified ]]; then
  champion=$(<"$verified")
else
  champion=$(k logs "job/$replay" | tail -1 | jq -er '.model.model_version')
fi
[[ $champion =~ ^[a-f0-9]{64}$ ]]
mkdir -p .artifacts
t=$(mktemp -d .artifacts/run.XXXXXX)
job=''
cleanup(){
  if [[ -n $job ]]; then k delete "$job" --ignore-not-found --wait=true --cascade=foreground >/dev/null; fi
  k delete configmap train20-code --ignore-not-found >/dev/null
  rm -rf "$t"
}
trap cleanup EXIT
files=(train.py history.py audit.py ../model.py ../sources.py feature_store.yaml "$u/ml/feature_repo/fraud_features.py" "$u"/ml/fraud_ml/{__init__,profile,evaluate}.py)
k create configmap train20-code "${files[@]/#/--from-file=}" --from-literal=champion="$champion" --dry-run=client -o yaml | k apply -f -
job=$(k create -f job.yaml -o name)
echo "$job"
deadline=$(k get "$job" -o jsonpath='{.spec.activeDeadlineSeconds}')
if ! k wait "$job" --for=jsonpath='{.status.conditions[0].status}'=True --timeout="$((deadline + 30))s" ||
   [[ $(k get "$job" -o jsonpath='{.status.conditions[0].type}') == Fail* ]] ||
   ! k wait "$job" --for=condition=Complete --timeout=30s; then
  k logs "$job" --tail=40 | grep -v '"ubj":' >&2 || true
  k get pod -l "job-name=${job#*/}" -o jsonpath='{.items[*].status.containerStatuses[*].state.terminated.reason}' >&2
  exit 1
fi
k logs "$job" > "$t/log"
tail -1 "$t/log" | jq -e --arg job "$job" --arg replay "$replay" --arg revision "$revision" '.report + {job:$job, replay:$replay, upstream:$revision} | select(.promoted==false and (.features|length)==20)' > "$t/report.json"
digest=$(jq -er '.candidate.sha256 | select(test("^[a-f0-9]{64}$"))' "$t/report.json")
tail -1 "$t/log" | jq -er '.ubj' | base64 --decode > "$t/model.ubj"
echo "$digest  $t/model.ubj" | sha256sum -c -
mv "$t/model.ubj" ".artifacts/$digest.ubj"
mv "$t/report.json" report.json
cat report.json
