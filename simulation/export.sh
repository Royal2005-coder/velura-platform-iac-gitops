#!/usr/bin/env bash
set -euo pipefail
export PATH=$HOME/.local/bin:$PATH
umask 077
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
kubectl -n velura-sim get jobs -o json > "$t/state"
if jq -e '[.items[] | select(.metadata.name | test("^replay-[0-9]+$"))] | max_by(.metadata.creationTimestamp) | any(.status.conditions[]?; .type=="Failed" and .status=="True")' "$t/state" >/dev/null; then
  kubectl -n velura-sim patch cronjob replay --type=merge -p '{"spec":{"suspend":true}}'
  echo 'Replay exhausted retries. Inspect the failed job before resuming.' >&2
  exit 1
fi
# Cloud publication is owned by the committed-journal bridge.
