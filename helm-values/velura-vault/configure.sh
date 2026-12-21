#!/bin/sh
set -eu
vault audit list | grep -q '^file/' || vault audit enable file file_path=/vault/audit/audit.log mode=0600
vault secrets list | grep -q '^velura/' || vault secrets enable -path=velura -version=2 kv
vault auth list | grep -q '^kubernetes/' || vault auth enable kubernetes
vault write auth/kubernetes/config kubernetes_host=https://kubernetes.default.svc:443
role() {
  name=$1; shift
  for path in "$@"; do
    printf 'path "velura/data/%s" { capabilities = ["read"] }\n' "$path"
  done | vault policy write "eso-$name" -
  vault write "auth/kubernetes/role/eso-$name" bound_service_account_names="velura-$name" bound_service_account_namespaces=observability-sec audience=vault token_policies="eso-$name" token_ttl=10m token_max_ttl=15m
}
role banking-core banking-core/iso8583 banking-core/webhooks banking-core/cnpg aws/barman-pitr
role risk-hotpath risk-hotpath/redis risk-hotpath/journal
role streaming-data aws/outbox-shipper data-platform/lakehouse data-platform/ghcr-pull
role aiops-agents aiops-agents/langfuse aiops-agents/llm-shared aiops-agents/nvidia data-platform/ghcr-pull aws/evidence-readonly
role data-platform data-platform/airflow data-platform/ghcr-pull data-platform/lakehouse data-platform/ansible
role card-fraud card-fraud/core-db data-platform/ghcr-pull
role datahub datahub/admin datahub/ghcr-pull
role observability observability/alertmanager
if ! vault kv metadata get -mount=velura banking-core/iso8583 >/dev/null 2>&1; then
  head -c 48 /dev/urandom | base64 | vault kv put -mount=velura -cas=0 banking-core/iso8583 pan_hmac_secret=- >/dev/null
fi
vault operator raft list-peers
