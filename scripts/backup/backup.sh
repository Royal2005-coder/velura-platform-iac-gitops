#!/usr/bin/env bash
# Daily data-platform backup: logical Postgres dumps (simulation, Airflow, Keycloak/Velura
# core), KFP MySQL dump, MinIO lakehouse mirror and SHA256 manifest, uploaded to the
# SeaweedFS S3 bucket on ai1 (off the kubernet1 node) with retention pruning.
set -euo pipefail
export AWS_ACCESS_KEY_ID="$S3_DST_ACCESS_KEY"
export AWS_SECRET_ACCESS_KEY="$S3_DST_SECRET_KEY"
export AWS_DEFAULT_REGION=us-east-1
STAMP="${BACKUP_STAMP:-$(date -u +%Y%m%dT%H%M%SZ)}"
PREFIX="${BACKUP_PREFIX:-backups/velura}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"
export S3_BUCKET="${S3_BUCKET:-bankops-delta}"
WORK="/tmp/velura-backup-$STAMP"
mkdir -p "$WORK"
trap 'rm -rf "$WORK"' EXIT
S3="python3 /opt/backup/s3.py"
cd "$WORK"

log() { echo "[backup $STAMP] $*"; }

# k3s network-policy ipset sync can lag a freshly started pod by ~1s; wait for TCP
# reachability (and retry) instead of failing on the first refused connection.
wait_tcp() { # host port
  local host=$1 port=$2 i
  for i in $(seq 1 30); do
    if timeout 2 bash -c "exec 3<>/dev/tcp/$host/$port" 2>/dev/null; then return 0; fi
    sleep 1
  done
  log "WARN: $host:$port not reachable after 30s"
  return 1
}

retry() { # attempts cmd...
  local n=$1; shift
  local i
  for i in $(seq 1 "$n"); do
    "$@" && return 0
    log "attempt $i/$n failed: $*"
    sleep 2
  done
  return 1
}

pg_dump_to() { # name host port user password db
  local name=$1 host=$2 port=$3 user=$4 pass=$5 db=$6
  log "pg_dump $name: $db@$host:$port"
  wait_tcp "$host" "$port" || true
  PGPASSWORD="$pass" retry 4 pg_dump -h "$host" -p "$port" -U "$user" -d "$db" -Fc -Z 6 -f "$name.dump"
  sha256sum "$name.dump" >> SHA256SUMS
}

pg_dump_to sim-pg pg 5432 "$PG_SIM_USER" "$PG_SIM_PASSWORD" "$PG_SIM_DB"
pg_dump_to airflow-pg airflow-postgres.data-platform.svc.cluster.local 5432 \
  "$PG_AIRFLOW_USER" "$PG_AIRFLOW_PASSWORD" "$PG_AIRFLOW_DB"
pg_dump_to core-keycloak postgres.database.svc.cluster.local 5432 \
  "$PG_CORE_USER" "$PG_CORE_PASSWORD" keycloak
pg_dump_to core-velura postgres.database.svc.cluster.local 5432 \
  "$PG_CORE_USER" "$PG_CORE_PASSWORD" velura

log "mysqldump kfp-mysql (mlpipeline, cachedb, metadb)"
wait_tcp mysql.kubeflow.svc.cluster.local 3306 || true
retry 4 mysqldump -h mysql.kubeflow.svc.cluster.local -P 3306 -u root \
  --single-transaction --quick --routines --triggers --databases mlpipeline cachedb metadb \
  > kfp-mysql.sql
gzip -9 kfp-mysql.sql
sha256sum kfp-mysql.sql.gz >> SHA256SUMS

log "mirror MinIO lakehouse -> s3://$S3_BUCKET/$PREFIX/$STAMP/minio/lakehouse"
wait_tcp minio-service.kubeflow.svc.cluster.local 9000 || true
wait_tcp bankops-seaweed.velura-sim.svc.cluster.local 9000 || true
retry 3 $S3 sync-minio \
  --src-endpoint http://minio-service.kubeflow.svc.cluster.local:9000 \
  --src-bucket lakehouse \
  --src-key "$S3_SRC_ACCESS_KEY" --src-secret "$S3_SRC_SECRET_KEY" \
  --dst-prefix "$PREFIX/$STAMP/minio/lakehouse"

python3 - "$STAMP" "$PREFIX" <<'PY'
import json, os, sys
stamp, prefix = sys.argv[1], sys.argv[2]
files = {f: os.path.getsize(f) for f in sorted(os.listdir(".")) if os.path.isfile(f)}
with open("manifest.json", "w", encoding="utf-8") as fh:
    json.dump({"stamp": stamp, "prefix": prefix, "files": files}, fh, indent=2, sort_keys=True)
PY
sha256sum manifest.json >> SHA256SUMS

for f in sim-pg.dump airflow-pg.dump core-keycloak.dump core-velura.dump kfp-mysql.sql.gz manifest.json SHA256SUMS; do
  $S3 put "$f" "$PREFIX/$STAMP/$f"
done

$S3 prune --prefix "$PREFIX/" --days "$RETENTION_DAYS" --keep "$STAMP"
log "done: s3://$S3_BUCKET/$PREFIX/$STAMP/"
