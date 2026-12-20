#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
python3 fixture.py "$work"
cache=$HOME/.cache/velura-sim
flock -w 600 /tmp/velura-phase.lock docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges --memory=1400m --memory-swap=1400m --cpus=1.5 --pids-limit=128 -u "$(id -u):$(id -g)" -v "$cache/serve:/serve:ro" -v "$cache/kfp:/kfp:ro" -v "$PWD:/check:ro" -v "$PWD/../../../card-fraud-platform/services/predictor:/app:ro" -v "$work:/work" -w /work -e MODEL_DIR=/work -e HOME=/work -e PYTHONPATH=/serve:/kfp -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -e PYTHONDONTWRITEBYTECODE=1 python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 python /check/parity.py
