#!/usr/bin/env bash
# Invoke under the shared phase lock, once per dependency revision.
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl -n velura-sim "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
if [[ ! -f .runtime/flow/airflow/__init__.py ]]; then bash deps.sh flow; fi
bash deps.sh spark
k apply -f stage.yaml
trap 'k delete pod batch-stage --ignore-not-found --grace-period=1' EXIT
k wait pod/batch-stage --for=condition=Ready --timeout=120s
k exec batch-stage -- sh -ec 'mkdir -p /batch/tables; rm -rf /batch/install; mkdir /batch/install'
tar -C .runtime -cf - java spark flow | k exec -i batch-stage -- tar xf - -C /batch/install
k exec batch-stage -- sh -ec 'cd /batch; install/java/bin/java -version; test -x install/spark/bin/spark-submit; test -x install/flow/bin/airflow; rm -rf runtime; mv install runtime'
