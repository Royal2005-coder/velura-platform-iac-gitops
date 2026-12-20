#!/bin/bash
# Prepare a release package without submitting a run or contacting the registry.
set -euo pipefail
cd "$(dirname "$0")"
upstream=../../../card-fraud-platform
revision=$(git -C "$upstream" rev-parse HEAD)
git -C "$upstream" diff --quiet HEAD -- ml
out=$HOME/.local/state/velura-kfp/$revision
mkdir -pm 700 "$out"
cp "$upstream/ml/pipelines/train_fraud_model.py" "$out/"
flock -w 600 /tmp/velura-phase.lock docker run --rm --network none --cpus=1 --memory=512m --memory-swap=512m --cap-drop ALL --security-opt no-new-privileges -u "$(id -u):$(id -g)" -v "$HOME/.cache/velura-sim/kfp:/kfp:ro" -v "$out:/work" -w /work -e HOME=/tmp -e PYTHONPATH=/kfp -e ML_IMAGE="ghcr.io/cvinhnguyen/fraud-ml-train:$revision" python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 python -B train_fraud_model.py --compile
../../.venv/bin/python - "$out/train_fraud_model.yaml" <<'PY'
import sys,yaml
with open(sys.argv[1]) as f:
    pipeline=next(yaml.safe_load_all(f))
steps=pipeline['root']['dag']['tasks']
if len(steps)!=7: raise ValueError(list(steps))
print('KFP:',sorted(steps))
PY
