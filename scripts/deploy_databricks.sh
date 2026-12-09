#!/usr/bin/env bash
set -euo pipefail

# Fail-closed Databricks Asset Bundle deployment script for VELURA.
# Requires DATABRICKS_HOST and either DATABRICKS_TOKEN or OAuth M2M credentials.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
TARGET="${1:-velura_dev}"
export PATH="${HOME}/.local/bin:${PATH}"

if ! command -v databricks >/dev/null 2>&1; then
  echo "[error] databricks CLI not found in PATH or ~/.local/bin. Run scripts/install_tools.sh first." >&2
  exit 1
fi

if [[ -z "${DATABRICKS_HOST:-}" ]]; then
  echo "[error] Fail-closed: DATABRICKS_HOST is not set." >&2
  exit 1
fi

HAS_PAT=false
HAS_OAUTH=false
if [[ -n "${DATABRICKS_TOKEN:-}" ]]; then
  HAS_PAT=true
fi
if [[ -n "${DATABRICKS_CLIENT_ID:-}" && -n "${DATABRICKS_CLIENT_SECRET:-}" ]]; then
  HAS_OAUTH=true
fi

if [[ "$HAS_PAT" == "false" && "$HAS_OAUTH" == "false" ]]; then
  echo "[error] Fail-closed: neither DATABRICKS_TOKEN nor DATABRICKS_CLIENT_ID/DATABRICKS_CLIENT_SECRET is set." >&2
  exit 1
fi

if [[ "$HAS_PAT" == "true" && "$HAS_OAUTH" == "true" && -z "${DATABRICKS_AUTH_TYPE:-}" ]]; then
  export DATABRICKS_AUTH_TYPE="oauth-m2m"
fi

cd "${REPO_ROOT}/databricks"
echo "[velura] Validating Databricks Asset Bundle (target=${TARGET})..."
databricks bundle validate --strict -t "${TARGET}"

echo "[velura] Deploying Databricks Asset Bundle (target=${TARGET})..."
databricks bundle deploy -t "${TARGET}"
echo "[velura] Databricks bundle deployed for target ${TARGET}."
