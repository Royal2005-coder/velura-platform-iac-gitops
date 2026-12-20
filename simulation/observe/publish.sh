#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl -n velura-sim --request-timeout=15s "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
k create configmap bankops-metrics --from-file="$HOME/.local/state/velura-observe/metrics.json" --dry-run=client -o yaml | k apply -f -
