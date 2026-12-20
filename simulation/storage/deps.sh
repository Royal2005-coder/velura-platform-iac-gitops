#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
rm -rf .runtime
mkdir .runtime
image=$(awk '/image: python@/ {print $2}' ../stage.yaml)
docker run --rm --memory=256m --cpus=1 --cap-drop ALL --security-opt no-new-privileges \
  -u "$(id -u):$(id -g)" -v "$PWD:/stage" "$image" pip install --only-binary=:all: \
  --no-compile --disable-pip-version-check --no-cache-dir --target /stage/.runtime \
  -r /stage/requirements.txt
