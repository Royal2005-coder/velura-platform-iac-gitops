#!/usr/bin/env bash
# Backup the MLflow tracking store PVC (sqlite DB + model artifacts) as a tar.gz.
# Runs in data-platform with mlflow-data mounted read-only at /data.
set -euo pipefail
export AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY"
export AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY"
export AWS_DEFAULT_REGION=us-east-1
STAMP="${BACKUP_STAMP:-$(date -u +%Y%m%dT%H%M%SZ)}"
PREFIX="${BACKUP_PREFIX:-backups/velura}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"
export S3_BUCKET="${S3_BUCKET:-bankops-delta}"
WORK="/tmp/velura-mlflow-backup-$STAMP"
mkdir -p "$WORK"
trap 'rm -rf "$WORK"' EXIT
S3="python3 /opt/backup/s3.py"

tar -C /data -czf "$WORK/mlflow-data.tar.gz" .
sha256sum "$WORK/mlflow-data.tar.gz" > "$WORK/SHA256SUMS"
$S3 put "$WORK/mlflow-data.tar.gz" "$PREFIX/$STAMP/mlflow-data.tar.gz"
$S3 put "$WORK/SHA256SUMS" "$PREFIX/$STAMP/mlflow-SHA256SUMS"
$S3 prune --prefix "$PREFIX/" --days "$RETENTION_DAYS" --keep "$STAMP"
echo "[mlflow-backup $STAMP] done: s3://$S3_BUCKET/$PREFIX/$STAMP/mlflow-data.tar.gz"
