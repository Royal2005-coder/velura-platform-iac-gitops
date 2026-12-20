#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
cache=$HOME/.cache/velura-sim/charts
mkdir -p "$cache"
chart(){
  local name=${1##*/} file=$cache/${1##*/}-$2.tgz
  [[ -f $file ]] || helm pull "oci://$1" --version "$2" -d "$cache"
  echo "$3  $file" | sha256sum -c -
}
chart quay.io/jetstack/charts/cert-manager v1.21.1 c27101f3f3e2349fb4a9e704316105bf7b52ad73b8c8257d3498ef7f2f6a4adc
chart ghcr.io/kserve/charts/kserve-crd v0.21.0 d89b164bec2d0097421c6628f4c1ae3129c7d3777c56fe1441f9816696341806
chart ghcr.io/kserve/charts/kserve-resources v0.21.0 cf3a7dc3b44ebc6cd508d20cd99808041a9a66ef366383789f19fe6d9be32241
for ns in cert-manager kserve bankops-serving; do
  k get ns "$ns" -o name --ignore-not-found | grep -q . || k create namespace "$ns"
done
helm upgrade --install cert-manager "$cache/cert-manager-v1.21.1.tgz" -n cert-manager -f cert.yaml --wait --timeout 150s --rollback-on-failure
helm upgrade --install kserve-crd "$cache/kserve-crd-v0.21.0.tgz" -n kserve --timeout 120s --wait
helm template kserve "$cache/kserve-resources-v0.21.0.tgz" -n kserve -f standard.yaml | ../../../.venv/bin/python scope.py | k -n kserve apply --server-side --field-manager=bankops-kserve -f -
k -n kserve wait --for=condition=Ready certificate --all --timeout=100s
k -n kserve rollout status deploy/kserve-controller-manager --timeout=150s
