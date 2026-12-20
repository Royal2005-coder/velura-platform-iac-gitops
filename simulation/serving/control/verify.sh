#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
kubectl -n bankops-serving wait --for=condition=Ready inferenceservice/card-fraud --timeout=60s
log=$(mktemp)
kubectl -n bankops-serving port-forward --address 127.0.0.1 service/card-fraud-predictor 18808:80 >"$log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || :; rm -f "$log"' EXIT
timeout 15 grep -m1 'Forwarding from 127.0.0.1' < <(tail --pid="$pid" -n+1 -f "$log") || { cat "$log"; exit 1; }
python3 verify.py
