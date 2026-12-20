#!/usr/bin/env bash
# Export the gold layer of the batch medallion run from the velura-sim batch pod to
# /tmp/lh/gold (host). Input for upload_gold.py (s3://lakehouse/gold in MinIO).
# Usage: simulation/kfp/export_gold.sh [dest-dir]   (default /tmp/lh)
set -euo pipefail
K=/usr/local/bin/kubectl
DEST="${1:-/tmp/lh}"
mkdir -p "$DEST"
cd "$DEST"
rm -rf gold gold.tar
$K -n velura-sim exec deploy/batch-medallion -- python -c "
import tarfile, sys
tf = tarfile.open(fileobj=sys.stdout.buffer, mode='w|')
tf.add('/tables/current/gold', arcname='gold')
tf.close()
" > gold.tar 2>/dev/null
tar xf gold.tar
ls gold
