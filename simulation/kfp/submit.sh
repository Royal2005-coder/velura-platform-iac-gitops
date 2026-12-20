#!/usr/bin/env bash
# Compile, upload and run the 7-step banking fraud pipeline `velura_bank_fraud_train` on KFP.
# Run on the k3s host (kubernet1):
#   simulation/kfp/submit.sh --build            # build + push + cosign-sign the ML image, then run
#   simulation/kfp/submit.sh                    # reuse image :$VERSION, compile + upload + run
#   simulation/kfp/submit.sh --no-run           # compile + upload only
# Env: VERSION (default 1.0.0), LABEL_AS_OF (default 2026-10-15),
#      KFP_PYTHONPATH (dir holding the kfp package, default ~/.cache/velura-sim/kfp)
set -euo pipefail
K=/usr/local/bin/kubectl
HERE="$(cd "$(dirname "$0")" && pwd)"
VERSION="${VERSION:-1.0.0}"
IMAGE="ghcr.io/royal2005-coder/banking-ml-train:${VERSION}"
LABEL_AS_OF="${LABEL_AS_OF:-2026-10-15}"
export PYTHONPATH="${KFP_PYTHONPATH:-$HOME/.cache/velura-sim/kfp}:$HERE"
export ML_IMAGE="$IMAGE"
export KFP_HOST="http://127.0.0.1:31888"

BUILD=0
RUN=1
for a in "$@"; do
  case "$a" in
    --build) BUILD=1 ;;
    --no-run) RUN=0 ;;
    *) echo "unknown flag $a" >&2; exit 64 ;;
  esac
done

if [ "$BUILD" = 1 ]; then
  docker build -t "$IMAGE" "$HERE"
  docker push "$IMAGE"
  export PATH="$HOME/.local/bin:$PATH"
  export COSIGN_PASSWORD=""
  REF="$(docker inspect --format='{{index .RepoDigests 0}}' "$IMAGE")"
  cosign sign --key "$HOME/.velura-keys/cosign.key" --use-signing-config=false \
    --new-bundle-format=false --tlog-upload=false --yes "$REF"
  cosign verify --key "$HOME/.velura-keys/cosign.pub" --insecure-ignore-tlog=true "$REF" >/dev/null
  echo "built and signed $REF"
fi

PF_PID=""
cleanup() { [ -n "$PF_PID" ] && kill "$PF_PID" 2>/dev/null || true; }
trap cleanup EXIT
if [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "$KFP_HOST/apis/v1/healthz" || true)" != "200" ]; then
  $K -n kubeflow port-forward svc/ml-pipeline 31888:8888 >/tmp/velura-kfp-pf.log 2>&1 &
  PF_PID=$!
  for i in $(seq 1 30); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "$KFP_HOST/apis/v1/healthz" || true)" = "200" ] && break
    sleep 0.5
  done
fi
[ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "$KFP_HOST/apis/v1/healthz" || true)" = "200" ] \
  || { echo "KFP API not reachable on $KFP_HOST" >&2; exit 1; }

cd "$HERE"
ARGS=(--compile --upload "$VERSION")
if [ "$RUN" = 1 ]; then
  ARGS+=(--run --label-as-of "$LABEL_AS_OF")
fi
python3 pipeline_bank_fraud.py "${ARGS[@]}"
