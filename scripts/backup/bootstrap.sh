#!/usr/bin/env bash
# Idempotent bootstrap for the Velura backup CronJobs. Run on the k3s host:
#   scripts/backup/bootstrap.sh
# Creates (out-of-band, never committed):
#   velura-sim/velura-backup        Postgres/MySQL/S3 credentials for backup.sh
#   data-platform/velura-backup-s3  S3 credentials for the MLflow PVC backup
#   ghcr-pull copies in velura-sim, velura-vault, data-platform
# Vault custody (velura-vault/vault-custody) is pushed separately from the operator
# workstation: scripts/backup/push_vault_custody.ps1 (DPAPI -> Secret, no echo).
set -euo pipefail
K="${KUBECTL:-/usr/local/bin/kubectl}"
k() { "$K" "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }

sec() { # ns name key
  k -n "$1" get secret "$2" -o json | python3 -c '
import base64, json, sys
data = json.load(sys.stdin)["data"]
sys.stdout.write(base64.b64decode(data[sys.argv[1]]).decode())
' "$3"
}

umask 077
tmp="$(mktemp)"; trap 'rm -f "$tmp"' EXIT

# --- ghcr-pull in the namespaces that run signed Velura images ---
for ns in velura-sim velura-vault data-platform; do
  if ! k -n "$ns" get secret ghcr-pull >/dev/null 2>&1; then
    k -n kubeflow get secret ghcr-pull -o json | python3 -c '
import json,sys
d=json.load(sys.stdin)
d["metadata"]={"name":"ghcr-pull","namespace":sys.argv[1]}
print(json.dumps(d))
' "$ns" | k apply -f - >/dev/null
    echo "copied ghcr-pull -> $ns"
  fi
done

# --- SeaweedFS backup destination credentials (velura-sim/bankops-seaweed) ---
read -r DST_KEY DST_SECRET < <(sec velura-sim bankops-seaweed config.json | python3 -c '
import json,sys
c=json.load(sys.stdin)["identities"][0]["credentials"][0]
print(c["accessKey"], c["secretKey"])')

# --- velura-sim/velura-backup ---
{
  echo "PG_SIM_USER=$(sec velura-sim replay-db PGUSER)"
  echo "PG_SIM_PASSWORD=$(sec velura-sim replay-db PGPASSWORD)"
  echo "PG_SIM_DB=$(sec velura-sim replay-db PGDATABASE)"
  echo "PG_AIRFLOW_USER=airflow"
  echo "PG_AIRFLOW_PASSWORD=$(sec data-platform airflow-secrets postgres-password)"
  echo "PG_AIRFLOW_DB=airflow"
  echo "PG_CORE_USER=$(sec database postgres-secret POSTGRES_USER)"
  echo "PG_CORE_PASSWORD=$(sec database postgres-secret POSTGRES_PASSWORD)"
  echo "S3_SRC_ACCESS_KEY=$(sec kubeflow s3-credentials access_key)"
  echo "S3_SRC_SECRET_KEY=$(sec kubeflow s3-credentials secret_key)"
  echo "S3_DST_ACCESS_KEY=$DST_KEY"
  echo "S3_DST_SECRET_KEY=$DST_SECRET"
  echo "S3_ENDPOINT=http://bankops-seaweed.velura-sim.svc.cluster.local:9000"
  echo "S3_BUCKET=bankops-delta"
} > "$tmp"
k -n velura-sim create secret generic velura-backup --from-env-file="$tmp" --dry-run=client -o yaml | k apply -f - >/dev/null
echo "applied velura-sim/velura-backup"

# --- data-platform/velura-backup-s3 (MLflow PVC backup) ---
{
  echo "S3_ACCESS_KEY=$DST_KEY"
  echo "S3_SECRET_KEY=$DST_SECRET"
  echo "S3_ENDPOINT=http://bankops-seaweed.velura-sim.svc.cluster.local:9000"
  echo "S3_BUCKET=bankops-delta"
} > "$tmp"
k -n data-platform create secret generic velura-backup-s3 --from-env-file="$tmp" --dry-run=client -o yaml | k apply -f - >/dev/null
echo "applied data-platform/velura-backup-s3"
