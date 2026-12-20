#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl -n velura-sim "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
k apply -f stage.yaml
trap 'k delete pod bankops-stage --ignore-not-found --wait=false' EXIT
k wait pod/bankops-stage --for=condition=Ready --timeout=90s
if [[ $(k exec bankops-stage -- sh -c 'if test -d /runtime/client; then echo installed; fi') == installed ]]; then
  exit 0
fi
bash deps.sh
k exec bankops-stage -- sh -ec 'rm -rf /runtime/install; mkdir /runtime/install'
tar -C .runtime -cf - . | k exec -i bankops-stage -- tar xf - -C /runtime/install
k exec bankops-stage -- env PYTHONPATH=/runtime/install OPENBLAS_NUM_THREADS=1 python -B -c 'import boto3,deltalake,pyarrow; print(boto3.__version__,deltalake.__version__,pyarrow.__version__)'
k exec bankops-stage -- mv /runtime/install /runtime/client
