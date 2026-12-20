#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl -n velura-sim "$@"; }
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
mkdir "$t/lib"
image=$(awk '/image: python@/ {print $2}' stage.yaml)
docker run --rm --memory=300m --cpus=2 -u "$(id -u):$(id -g)" -v "$PWD/requirements.txt:/deps.txt:ro" -v "$t/lib:/deps" "$image" pip install --no-deps --no-compile --disable-pip-version-check --no-cache-dir --only-binary=:all: --target /deps -r /deps.txt
fetch(){ curl -fsSL --max-time 180 "$1" -o "$t/${1##*/}"; }
fetch https://huggingface.co/bartowski/SmolLM2-360M-Instruct-GGUF/resolve/7be6f65f1db715fe5dc5a4634c0d459b4eed42ec/SmolLM2-360M-Instruct-Q5_K_M.gguf
encoder=https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/1110a243fdf4706b3f48f1d95db1a4f5529b4d41
fetch "$encoder/onnx/model_quint8_avx2.onnx"
fetch "$encoder/tokenizer.json"
cp models.sha256 "$t/"
(cd "$t" && sha256sum -c models.sha256)
k delete pod support-stage --ignore-not-found --grace-period=1 --timeout=30s
trap 'k delete pod support-stage --ignore-not-found --grace-period=1 --timeout=30s; rm -rf "$t"' EXIT
k apply -f stage.yaml
k wait pod/support-stage --for=condition=Ready --timeout=90s
k exec support-stage -- rm -rf /assets/lib
tar -C "$t" -cf - lib SmolLM2-360M-Instruct-Q5_K_M.gguf model_quint8_avx2.onnx tokenizer.json models.sha256 | k exec -i support-stage -- tar xf - -C /assets
k exec support-stage -- sh -ec 'cd /assets && sha256sum -c models.sha256 && PYTHONPATH=/assets/lib:/libexec OPENBLAS_NUM_THREADS=1 python -B -c "import tokenizers, onnxruntime"'
