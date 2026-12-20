#!/bin/bash
set -euo pipefail
cache=$HOME/.cache/velura-sim
mkdir -p "$cache"
stage(){
  local name=$1; shift
  if [[ -d $cache/$name ]]; then return; fi
  local tmp
  tmp=$(mktemp -d "$cache/$name.XXXXXX")
  flock -w 600 /tmp/velura-phase.lock docker run --rm --memory=1200m --memory-swap=1200m --cpus=1 --cap-drop ALL --security-opt no-new-privileges -u "$(id -u):$(id -g)" -v "$tmp:/deps" python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 python -m pip install --no-compile --no-cache-dir --target=/deps "$@"
  mv -T "$tmp" "$cache/$name"
}
stage serve kserve==0.21.0 xgboost-cpu==3.0.2 numpy==2.2.6
stage kfp kfp==2.14.6 kfp-kubernetes==2.14.6
stage catalog 'acryl-datahub[datahub-lite]==1.9.0.5' openlineage-python==1.56.0
