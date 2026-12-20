#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
image=$(awk '/image: python@/ {print $2}' stage.yaml)
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
mkdir "$t/lib"
docker run --rm --memory=345m --cpus=1 -u "$(id -u):$(id -g)" -v "$PWD/requirements.txt:/deps.txt:ro" -v "$t/lib:/deps" "$image" pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --no-compile --target /deps -r /deps.txt
bash stage.sh "$t/lib"
