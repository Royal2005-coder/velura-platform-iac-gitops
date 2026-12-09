#!/usr/bin/env bash
set -euo pipefail

# One-shot GitHub + GitHub Actions Secrets + GHCR + Safe Flux CD GitOps sync for Royal2005-coder.
# Prerequisites:
#   gh auth login -s repo,write:packages,read:packages,workflow

export PATH="${HOME}/.local/bin:${PATH}"
WORKSPACE_ROOT="/home/kubernet1/aws-databrick-banking-mlops"
GH_OWNER="${GH_OWNER:-Royal2005-coder}"
GH_ORG_LOWER="$(echo "$GH_OWNER" | tr '[:upper:]' '[:lower:]')"
COSIGN_KEY="${COSIGN_KEY:-${HOME}/.velura-keys/cosign.key}"

if ! gh auth status >/dev/null 2>&1; then
  echo "[error] GitHub CLI is not authenticated. Run:" >&2
  echo "  gh auth login -s repo,write:packages,read:packages,workflow" >&2
  exit 1
fi

echo "=== 1. Creating/pushing all 3 VELURA repositories under ${GH_OWNER} ==="
for repo in velura-platform-iac-gitops velura-banking-core-integration velura-modelops-governance; do
  dir="${WORKSPACE_ROOT}/${repo}"
  cd "$dir"
  if gh repo view "${GH_OWNER}/${repo}" >/dev/null 2>&1; then
    echo "[exists] https://github.com/${GH_OWNER}/${repo}"
    git remote set-url origin "https://github.com/${GH_OWNER}/${repo}.git"
    git push -u origin main
  else
    gh repo create "${GH_OWNER}/${repo}" --public --source=. --remote=origin --push \
      --description "VELURA Hybrid Cloud Banking MLOps (${repo})"
  fi
done

echo "=== 2. Setting COSIGN_PRIVATE_KEY GitHub Actions secret for image signing ==="
if [[ -r "$COSIGN_KEY" ]]; then
  for repo in velura-banking-core-integration velura-modelops-governance; do
    gh secret set COSIGN_PRIVATE_KEY --repo "${GH_OWNER}/${repo}" < "$COSIGN_KEY"
    echo "[ok] COSIGN_PRIVATE_KEY uploaded to ${GH_OWNER}/${repo}"
  done
else
  echo "[warn] ${COSIGN_KEY} not found; skipping GitHub Actions COSIGN_PRIVATE_KEY secret upload."
fi

echo "=== 3. Logging Docker into ghcr.io for ${GH_ORG_LOWER} ==="
gh auth token | docker login ghcr.io -u "$GH_OWNER" --password-stdin

echo "=== 4. Next step: build/mirror/sign images and sync Flux CD safely ==="
echo "  GH_ORG=${GH_ORG_LOWER} ${WORKSPACE_ROOT}/velura-platform-iac-gitops/scripts/build_and_sign_images.sh"
echo "  kubectl apply -k ${WORKSPACE_ROOT}/velura-platform-iac-gitops/k8s/namespaces"
echo "  kubectl apply -f ${WORKSPACE_ROOT}/velura-platform-iac-gitops/k8s/clusters/velura/flux-system/gotk-sync.yaml"
