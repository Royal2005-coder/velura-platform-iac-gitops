#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
k() { kubectl -n velura-sim "$@"; }
k apply -f policies.yaml
for secret in replay-db pg-admin; do
  if [[ -z $(k get secret "$secret" --ignore-not-found -o name) ]]; then
    if [[ -n $(k get pvc pg-data --ignore-not-found -o name) ]]; then
      echo "Restore missing $secret for existing pg-data" >&2
      exit 1
    fi
    {
      if [[ $secret == replay-db ]]; then
        printf 'PGHOST=pg\nPGPORT=5432\nPGDATABASE=simulation\nPGUSER=replay\nPGPASSWORD=%s\nREDIS_PASSWORD=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 32)"
      else
        printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)"
      fi
    } | k create secret generic "$secret" --from-env-file=/dev/stdin
  fi
done
k apply -f databases.yaml
for app in pg redis; do k rollout status deployment/$app --timeout=120s; done
