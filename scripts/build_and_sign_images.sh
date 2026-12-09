#!/usr/bin/env bash
set -euo pipefail

# Build, Trivy-scan, Syft-SBOM, push, and Cosign-sign all VELURA production images, and mirror+sign the
# upstream images referenced by k8s/ so Kyverno restrict-registry + verifyImages admit every workload.
#
# Usage:
#   GH_ORG=royal2005-coder COSIGN_KEY=~/.velura-keys/cosign.key ./scripts/build_and_sign_images.sh [all|custom|mirror]
#
# Notes:
# - GitHub Actions in velura-banking-core-integration / velura-modelops-governance build+scan+sign the custom
#   images on every push to main (authoritative path). `custom` here is the equivalent local/offline path.
# - Signatures are key-based and offline (no Rekor upload); verify with:
#     cosign verify --key ~/.velura-keys/cosign.pub --insecure-ignore-tlog=true ghcr.io/<org>/<image>:<tag>
# - Requires `docker login ghcr.io` (e.g. `gh auth token | docker login ghcr.io -u <user> --password-stdin`).

export PATH="${HOME}/.local/bin:${PATH}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKSPACE_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

MODE="${1:-all}"
GH_ORG="${GH_ORG:-royal2005-coder}"
TAG="${TAG:-1.0.0}"
PLATFORM="${PLATFORM:-linux/amd64}"
COSIGN_KEY="${COSIGN_KEY:-${HOME}/.velura-keys/cosign.key}"
SBOM_DIR="${SBOM_DIR:-${WORKSPACE_ROOT}/sboms}"
export COSIGN_PASSWORD="${COSIGN_PASSWORD:-}"

for bin in docker trivy syft cosign; do
  command -v "$bin" >/dev/null 2>&1 || { echo "[error] Required tool '$bin' not found in PATH." >&2; exit 1; }
done
docker info >/dev/null 2>&1 || { echo "[error] Docker daemon is not running." >&2; exit 1; }
[[ -r "$COSIGN_KEY" ]] || { echo "[error] Cosign private key not found at '${COSIGN_KEY}'." >&2; exit 1; }
mkdir -p "$SBOM_DIR"

# Push a tag and print the registry manifest digest of exactly what was pushed.
push_and_digest() {
  local ref="$1" out digest
  out="$(docker push --platform "$PLATFORM" "$ref" 2>&1 || docker push "$ref" 2>&1)"
  echo "$out" >&2
  digest="$(echo "$out" | grep -oE 'digest: sha256:[a-f0-9]{64}' | tail -n1 | awk '{print $2}')"
  if [[ -z "$digest" ]]; then
    echo "[error] could not determine pushed digest for ${ref}" >&2
    return 1
  fi
  echo "${ref%:*}@${digest}"
}

sign_digest() {
  local digest_ref="$1"
  echo "[velura] Signing ${digest_ref} with Cosign (offline key, no tlog)..."
  # cosign v3: legacy .sig format (Kyverno keys attestor compatible), offline key, no Rekor upload.
  cosign sign --key "$COSIGN_KEY" --use-signing-config=false --new-bundle-format=false --tlog-upload=false --yes "$digest_ref"
}

build_scan_sign() {
  local context_dir="$1" target="$2"; shift 2
  local tags=("$@") primary="ghcr.io/${GH_ORG}/${target}:${tags[0]}"
  echo "[velura] Building ${primary} (target=${target})..."
  docker build --platform "$PLATFORM" --target "$target" -t "$primary" "$context_dir"
  echo "[velura] Trivy scan ${primary} (CRITICAL, fail on fixable)..."
  trivy image --scanners vuln --severity CRITICAL --ignore-unfixed --exit-code 1 --quiet "$primary"
  syft "$primary" -o spdx-json > "${SBOM_DIR}/${target}-${tags[0]}.spdx.json"
  local t ref digest_ref
  for t in "${tags[@]}"; do
    ref="ghcr.io/${GH_ORG}/${target}:${t}"
    docker tag "$primary" "$ref"
    digest_ref="$(push_and_digest "$ref")"
    sign_digest "$digest_ref"
  done
}

mirror_and_sign() {
  local upstream="$1" target_name="$2" target_tag="$3"
  local ref="ghcr.io/${GH_ORG}/${target_name}:${target_tag}" digest_ref
  echo "[velura] Mirroring ${upstream} -> ${ref} (${PLATFORM})..."
  docker pull --platform "$PLATFORM" "$upstream"
  docker tag "$upstream" "$ref"
  digest_ref="$(push_and_digest "$ref")"
  sign_digest "$digest_ref"
  echo "${digest_ref}" >> "${SBOM_DIR}/mirrored-digests.txt"
}

if [[ "$MODE" == "all" || "$MODE" == "custom" ]]; then
  CORE_DIR="${WORKSPACE_ROOT}/velura-banking-core-integration"
  for svc in auth-gateway scoring-api webhook-ingress mobile-bff paymentlab-switch outbox-s3-shipper; do
    build_scan_sign "$CORE_DIR" "$svc" "$TAG"
  done
  build_scan_sign "$CORE_DIR" "kserve-onnx-scorer" "v${TAG}" "v${TAG}-shadow" "v${TAG}-canary"

  MODELOPS_DIR="${WORKSPACE_ROOT}/velura-modelops-governance"
  for svc in agentgateway readonly-mcp drift-api langfuse-bridge; do
    build_scan_sign "$MODELOPS_DIR" "$svc" "$TAG"
  done
  build_scan_sign "$MODELOPS_DIR" "promotion-bridge" "v${TAG}"
fi

if [[ "$MODE" == "all" || "$MODE" == "mirror" ]]; then
  # Upstream banking/infra images mirrored into ghcr.io/<org>/* (Kyverno restrict-registry + verifyImages).
  mirror_and_sign "ghcr.io/cloudnative-pg/postgresql:16.4" "cnpg-postgres" "16.4"
  # apache/fineract publishes no semver tags on Docker Hub; pin the multi-arch index digest of :latest (2026-12-08).
  mirror_and_sign "apache/fineract@sha256:315aef34ce46e3cb61272be17f497723da2004a9d071fc0bcc2d5b2e9f611a04" "fineract-ledger" "$TAG"
  mirror_and_sign "quay.io/keycloak/keycloak:25.0.0" "keycloak" "25.0.0"
  mirror_and_sign "redis:7.2.5-alpine" "feast-redis" "7.2.5"
  mirror_and_sign "confluentinc/cp-schema-registry:7.7.0" "schema-registry" "7.7.0"
fi

echo "[velura] Done (${MODE}): images pushed and Cosign-signed under ghcr.io/${GH_ORG}/*"
