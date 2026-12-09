#!/usr/bin/env bash
set -euo pipefail

# Fail-closed K3s GitOps deployment script for VELURA (6 Zero-Trust namespaces).
# Validates manifests with kubeconform -strict first, then requires an active KUBECONFIG.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
export PATH="${HOME}/.local/bin:${PATH}"

if ! command -v kubeconform >/dev/null 2>&1; then
  echo "[error] kubeconform not found in PATH or ~/.local/bin. Run scripts/install_tools.sh first." >&2
  exit 1
fi

echo "[velura] Running kubeconform -strict validation across k8s/ manifests..."
mapfile -t MANIFESTS < <(find "${REPO_ROOT}/k8s" -type f -name '*.yaml' ! -name 'kustomization.yaml' | sort)
kubeconform -strict -ignore-missing-schemas -summary "${MANIFESTS[@]}"

KUBE_CFG="${KUBECONFIG:-${HOME}/.kube/config}"
if [[ ! -r "$KUBE_CFG" ]]; then
  echo "[error] Fail-closed: readable kubeconfig not found at '${KUBE_CFG}'. Cannot connect to K3s cluster." >&2
  exit 1
fi

if ! command -v kubectl >/dev/null 2>&1; then
  echo "[error] Fail-closed: kubectl CLI not found in PATH." >&2
  exit 1
fi

if ! command -v flux >/dev/null 2>&1; then
  echo "[error] Fail-closed: flux CLI not found in PATH or ~/.local/bin." >&2
  exit 1
fi

echo "[velura] Verifying K3s cluster reachability..."
kubectl --kubeconfig="$KUBE_CFG" cluster-info >/dev/null

echo "[velura] Applying 6 Zero-Trust namespaces and Flux GitOps sync..."
kubectl --kubeconfig="$KUBE_CFG" apply -k "${REPO_ROOT}/k8s/namespaces"
flux --kubeconfig="$KUBE_CFG" check --pre
kubectl --kubeconfig="$KUBE_CFG" apply -f "${REPO_ROOT}/k8s/clusters/velura/flux-system/gotk-sync.yaml"
echo "[velura] K3s GitOps deployment submitted successfully."
