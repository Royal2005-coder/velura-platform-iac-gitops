# Vault KV inventory (values never committed)

Mount `velura` (KV v2). All paths below are `velura/<path>` and are read-only for the ESO Kubernetes roles defined in `helm-values/velura-vault/configure.sh`.

| Path | Properties | Value source |
| --- | --- | --- |
| `banking-core/iso8583` | `pan_hmac_secret` | generated (configure.sh) |
| `banking-core/webhooks` | `lithic_hmac_secret`, `stripe_hmac_secret` | generated local secrets (48 hex chars) |
| `banking-core/cnpg` | `username`, `password`, `decision_dsn` | generated bootstrap credential; DSN targets `velura-pg-core-rw.banking-core.svc.cluster.local:5432/velura_banking` (CNPG manifest not yet installed) |
| `risk-hotpath/redis` | `password` | generated local secret (not consumed yet; feast-redis runs without requirepass) |
| `risk-hotpath/journal` | `decision_dsn` | same DSN as `banking-core/cnpg` |
| `aws/barman-pitr` | `access_key_id`, `secret_access_key`, `ca_crt` | local `velura_aws_mock` defaults + generated CA (`~/.local/state/velura-aws-mock/certs/velura-emulator-ca.pem`) |
| `aws/outbox-shipper` | `access_key_id`, `secret_access_key`, `ca_crt` | same local emulator values |
| `aws/evidence-readonly` | `access_key_id`, `secret_access_key` | same local emulator values |
| `aiops-agents/llm-shared` | `base_url`, `api_key`, `model` | `http://litellm.observability.svc.cluster.local:4000/v1`, LiteLLM master key from `observability/litellm-credentials`, model `commerce-text` |
| `aiops-agents/langfuse` | `public_key`, `secret_key` | generated local placeholder keys (`pk-lf-*` / `sk-lf-*`); no Langfuse host deployed, bridge forwarding disabled |

Root token and unseal key remain only in the DPAPI custody file `%LOCALAPPDATA%\VeluraVault\vault-k3s.dpapi` on the operator workstation (never in git or chat).
