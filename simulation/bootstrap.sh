#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl -n velura-sim "$@"; }
if k get cronjob replay >/dev/null 2>&1; then
  [[ $(k get cronjob replay -o jsonpath='{.spec.suspend}') == true ]] || { echo 'Suspend replay before staging.' >&2; exit 1; }
fi
[[ -z $(k get jobs -o json | jq -r '.items[] | select(.status.active>0) | .metadata.name') ]]
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
mkdir "$t/lib" "$t/corpus"
image=$(awk '/image: python@/ {print $2}' stage.yaml)
docker run --rm --memory=1g --cpus=2 -u "$(id -u):$(id -g)" -v "$PWD/requirements.txt:/deps.txt:ro" -v "$t/lib:/libexec" "$image" pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --no-compile --target /libexec -r /deps.txt
k apply -f stage.yaml
k wait pod/stage --for=condition=Ready --timeout=90s
tar -C "$t" -cf - lib corpus | k exec -i stage -- tar xf - -C /data
k exec stage -- env PYTHONPATH=/data/lib OPENBLAS_NUM_THREADS=1 python -c 'import xgboost, sklearn, pandas, pyarrow, psycopg, redis, yaml'
k delete pod stage --grace-period=1
