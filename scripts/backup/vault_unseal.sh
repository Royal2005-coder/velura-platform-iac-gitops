#!/usr/bin/env bash
# Idempotent Vault auto-unseal: checks seal status and submits the Shamir key only
# when the pod is sealed. The key is kept in the velura-vault/vault-custody Secret
# (provisioned from the operator DPAPI custody file, never in git).
set -euo pipefail
export VAULT_ADDR="${VAULT_ADDR:-https://vault.velura-vault.svc.cluster.local:8200}"
export VAULT_CACERT="${VAULT_CACERT:-/tls/ca.crt}"

# k3s network-policy ipset sync can lag a freshly started pod by ~1s.
for i in $(seq 1 15); do
  timeout 2 bash -c "exec 3<>/dev/tcp/vault.velura-vault.svc.cluster.local/8200" 2>/dev/null && break
  sleep 1
done

status="$(vault status -format=json 2>/dev/null || true)"
sealed="$(printf '%s' "$status" | python3 -c 'import json,sys
try:
    print(json.load(sys.stdin).get("sealed"))
except Exception:
    print("unknown")')"

if [ "$sealed" = "True" ] || [ "$sealed" = "true" ]; then
  vault operator unseal "$VAULT_UNSEAL_KEY" >/dev/null
  echo "vault was sealed -> unseal submitted"
elif [ "$sealed" = "False" ] || [ "$sealed" = "false" ]; then
  echo "vault sealed=$sealed (no action)"
else
  echo "vault status unavailable (sealed=$sealed)" >&2
  exit 1
fi
