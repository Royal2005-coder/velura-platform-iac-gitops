#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl -n bankops-serving "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
upstream=../../../../card-fraud-platform
[[ $(git -C "$upstream" rev-parse HEAD) == 7d98a161de54e34230b429293e6a4315e0c8ed3f ]]
git -C "$upstream" diff --quiet HEAD -- services/predictor/predictor.py
python3 ../fixture.py "$work"
cache=$HOME/.cache/velura-sim/serve
docker run --rm -i --network none --memory=320m --cpus=1 --cap-drop ALL \
  --security-opt no-new-privileges -u "$(id -u):$(id -g)" -v "$cache:/serve:ro" \
  -v "$work:/work" -e PYTHONPATH=/serve -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=1 \
  python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 python -B - /work <<'PY'
import sys,xgboost
model=xgboost.Booster(model_file=sys.argv[1]+'/model.ubj')
if model.feature_names != ['amount_vnd','is_ecom','is_atm','is_foreign','is_night']:
    raise ValueError('Unexpected feature contract')
model.save_model(sys.argv[1]+'/model.json')
PY
k apply -f runtime.yaml
k create -f stage.yaml
trap 'k delete pod predictor-stage --wait=false; rm -rf "$work"' EXIT
k wait pod/predictor-stage --for=condition=Ready --timeout=90s
if ! k exec predictor-stage -- test -d /runtime/serve; then
  k exec predictor-stage -- mkdir -p /runtime/stage
  tar -C "$cache" -cf - . | k exec -i predictor-stage -- tar -xf - -C /runtime/stage
  k exec predictor-stage -- mv /runtime/stage /runtime/serve
fi
k create configmap card-fraud-model --from-file="$work/model.json" --from-file="$work/metadata.json" --from-file="$upstream/services/predictor/predictor.py" --append-hash --dry-run=client -o yaml > "$work/config.yaml"
name=$(k apply -f "$work/config.yaml" -o jsonpath='{.metadata.name}')
sed "s/name: card-fraud-model}/name: $name}/" predictor.yaml | k apply -f -
k wait --for=condition=Ready inferenceservice/card-fraud --timeout=100s
