#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
input=${1:-$PWD/../batch/lineage.json}
test -s "$input"
state=$HOME/.local/state/velura-catalog
mkdir -pm700 "$state"
flock -w 600 /tmp/velura-phase.lock docker run --rm --network none --memory=768m --memory-swap=768m --cpus=1 -u "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges -v "$HOME/.cache/velura-sim/catalog:/deps:ro" -v "$PWD:/app:ro" -v "$input:/in/lineage.json:ro" -v "$state:/state" -e DATAHUB_TELEMETRY_ENABLED=false -e HOME=/tmp -e PYTHONPATH=/deps python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 python -B /app/ingest.py
