#!/usr/bin/env bash
# Vault Raft snapshot backup (integrity-checked with `vault operator raft snapshot inspect`)
# uploaded to SeaweedFS S3. Runs in velura-vault with vault-tls CA mounted at /tls.
set -euo pipefail
export AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY"
export AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY"
export AWS_DEFAULT_REGION=us-east-1
export VAULT_ADDR="${VAULT_ADDR:-https://vault.velura-vault.svc.cluster.local:8200}"
export VAULT_CACERT="${VAULT_CACERT:-/tls/ca.crt}"
STAMP="${BACKUP_STAMP:-$(date -u +%Y%m%dT%H%M%SZ)}"
PREFIX="${BACKUP_PREFIX:-backups/velura}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"
export S3_BUCKET="${S3_BUCKET:-bankops-delta}"
WORK="/tmp/velura-vault-backup-$STAMP"
mkdir -p "$WORK"
trap 'rm -rf "$WORK"' EXIT
S3="python3 /opt/backup/s3.py"

wait_tcp() { # host port
  local host=$1 port=$2 i
  for i in $(seq 1 30); do
    if timeout 2 bash -c "exec 3<>/dev/tcp/$host/$port" 2>/dev/null; then return 0; fi
    sleep 1
  done
  echo "[vault-backup] $host:$port not reachable after 30s" >&2
  return 1
}
wait_tcp vault.velura-vault.svc.cluster.local 8200

snapshot() {
  vault operator raft snapshot save "$WORK/vault-raft.snap" >/dev/null
  vault operator raft snapshot inspect "$WORK/vault-raft.snap" >/dev/null
}
for i in 1 2 3 4; do snapshot && break || { [ "$i" = 4 ] && exit 1; sleep 2; }; done
gzip -9 "$WORK/vault-raft.snap"
sha256sum "$WORK/vault-raft.snap.gz" > "$WORK/SHA256SUMS"
$S3 put "$WORK/vault-raft.snap.gz" "$PREFIX/$STAMP/vault-raft.snap.gz"
$S3 put "$WORK/SHA256SUMS" "$PREFIX/$STAMP/vault-SHA256SUMS"
$S3 prune --prefix "$PREFIX/" --days "$RETENTION_DAYS" --keep "$STAMP"
echo "[vault-backup $STAMP] done: s3://$S3_BUCKET/$PREFIX/$STAMP/vault-raft.snap.gz"
