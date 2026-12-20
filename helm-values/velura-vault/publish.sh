#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PATH=$HOME/.local/bin:$PATH
k(){ kubectl -n flux-system "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
cleanup(){
 if [[ -n ${pf:-} ]]; then kill "$pf" 2>/dev/null || true; fi
 k apply -f registry.yaml >/dev/null
 k rollout status deployment/velura-config --timeout=60s
}
trap cleanup EXIT
sed 's/readOnly: true/readOnly: false/' registry.yaml | k apply -f -
k rollout status deployment/velura-config --timeout=60s
kubectl -n flux-system port-forward svc/velura-config 15451:5000 >/dev/null 2>&1 & pf=$!
curl --retry-connrefused --retry 5 --retry-delay 1 -fsS http://127.0.0.1:15451/v2/ >/dev/null
revision=$(sha256sum artifact/*.yaml | sha256sum | cut -d' ' -f1)
flux push artifact oci://127.0.0.1:15451/velura/secrets:$revision --path=artifact --source=https://velura-config.flux-system.svc/velura/secrets --revision="local@sha256:$revision" --insecure-registry --output json | jq -er '.digest | select(startswith("sha256:"))' > digest.new
mv digest.new digest
cat digest
