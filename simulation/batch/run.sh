#!/usr/bin/env bash
# Host invocation: flock -w 600 /tmp/velura-phase.lock bash batch/run.sh
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl -n velura-sim "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
u=../../../card-fraud-platform
[[ $(git -C "$u" rev-parse HEAD) == 7d98a161de54e34230b429293e6a4315e0c8ed3f ]]
git -C "$u" diff --quiet HEAD -- pipelines/spark
files=(launch.sh status.py medallion.py transform.py "$u"/pipelines/spark/{ingest_bronze,build_silver,build_gold_pyspark,build_labels,build_features}.py)
k create configmap batch-medallion "${files[@]/#/--from-file=}" --dry-run=client -o yaml | k apply -f -
mkdir -p .runtime
t=$(mktemp -d .runtime/export.XXXXXX)
pod=deployment/batch-medallion
# Idle between daily runs: the Airflow/medallion harness is only needed during the
# phase, so scale it back to 0 on exit (frees ~190Mi on kubernet1).
cleanup() { rm -rf "$t"; k scale "$pod" --replicas=0 >/dev/null 2>&1 || true; }
trap cleanup EXIT
revision=$(sha256sum "${files[@]}" | sha256sum | cut -c1-16)
k create -f pod.yaml --dry-run=client -o json | jq --arg revision "$revision" '
  {apiVersion:"apps/v1",kind:"Deployment",metadata:.metadata,
   spec:{replicas:1,strategy:{type:"Recreate"},selector:{matchLabels:.metadata.labels},
   template:{metadata:{labels:.metadata.labels,annotations:{revision:$revision}},spec:.spec}}}' | k apply -f -
k rollout status "$pod" --timeout=180s
k exec "$pod" -- python /app/status.py trigger
for name in report lineage; do
  k exec "$pod" -- cat "/tables/current/$name.json" > "$t/$name.json"
done
jq -e --slurpfile report "$t/report.json" '.eventType == "COMPLETE" and .run.runId == $report[0].runId and (.outputs|length) == ($report[0].tables|length)' "$t/lineage.json" >/dev/null
mv "$t/report.json" .
mv "$t/lineage.json" .
cat report.json
