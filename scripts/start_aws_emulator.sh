#!/usr/bin/env bash
set -euo pipefail

# Starts aws-emulator (with telemetry disabled) on 127.0.0.1:9297, or runs the
# Python aws-emulator-compatible test server (`velura_aws_mock`) when --mock is passed.
#
# Never mutates the caller's global AWS_CA_BUNDLE (used by host HTTPS proxies);
# sets VELURA_EMULATOR_CA_BUNDLE for subprocess wrappers only.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

export EMULATOR_TELEMETRY=off
HOST="${VELURA_EMULATOR_HOST:-127.0.0.1}"
PORT="${VELURA_EMULATOR_PORT:-9297}"
USE_MOCK="${VELURA_USE_PYTHON_MOCK:-false}"
CERT_DIR="${VELURA_EMULATOR_CERT_DIR:-/tmp/velura-emulator-certs}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mock)
      USE_MOCK="true"
      shift
      ;;
    --port)
      PORT="$2"
      shift 2
      ;;
    --host)
      HOST="$2"
      shift 2
      ;;
    --cert-dir)
      CERT_DIR="$2"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $0 [--mock] [--host 127.0.0.1] [--port 9297] [--cert-dir DIR]"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

if [[ "$USE_MOCK" != "true" ]]; then
  EMULATOR_BIN="${VELURA_AWS_EMULATOR_BIN:-$(command -v aws-emulator || true)}"
  if [[ -n "$EMULATOR_BIN" ]]; then
    echo "[velura] Starting Rust aws-emulator on ${HOST}:${PORT} (telemetry=off)..."
    exec "$EMULATOR_BIN" --telemetry off --host "$HOST" --port "$PORT"
  fi
  CARGO_EMU_DIR="${REPO_ROOT}/../aws-emulator"
  if command -v cargo >/dev/null 2>&1 && [[ -f "${CARGO_EMU_DIR}/Cargo.toml" ]]; then
    echo "[velura] Starting aws-emulator-router via cargo (telemetry=off)..."
    exec cargo run --manifest-path "${CARGO_EMU_DIR}/Cargo.toml" -p aws-emulator-router -- --telemetry off
  fi
  echo "[velura] Rust aws-emulator binary / cargo not found; pass --mock to run Python velura_aws_mock." >&2
  exit 1
fi

mkdir -p "$CERT_DIR"
echo "[velura] Starting Python velura_aws_mock on https://${HOST}:${PORT} (EMULATOR_TELEMETRY=off)..."
if [[ -x "${REPO_ROOT}/.venv/bin/python3" ]]; then
  exec "${REPO_ROOT}/.venv/bin/python3" -m velura_aws_mock --host "$HOST" --port "$PORT" --cert-dir "$CERT_DIR"
else
  exec uv run --project "$REPO_ROOT" python3 -m velura_aws_mock --host "$HOST" --port "$PORT" --cert-dir "$CERT_DIR"
fi
