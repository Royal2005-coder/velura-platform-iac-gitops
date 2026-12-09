# VELURA live rollout on the shared K3s cluster `velura`

This cluster is **shared production**. Other tenants already run in `velura`, `velura-staging`, `bi-dss`,
`odoo-verify`, `ytu-ops`, `ai`, `ai-staging`, `auth`, `database`, `storage`, `networking`, `observability`,
and `flux-system`. VELURA only creates and manages these 5 namespaces: `banking-core`, `risk-hotpath`,
`streaming-data`, `aiops-agents`, and `observability-sec`.

## Rules

- **Never** run `flux bootstrap`, and never `kubectl apply -k k8s/namespaces` from an older checkout (older
  revisions re-declared `flux-system` with `enforce: restricted`). The base no longer declares `flux-system`.
- Flux only syncs `k8s/clusters/velura/overlays/*`, through the additive `GitRepository`/`Kustomization`
  objects in `k8s/clusters/velura/flux-system/gotk-sync.yaml`. The base planes under `k8s/<plane>/` are the
  reference architecture. The overlays adapt that architecture to the live cluster.
- The cluster runs only `source-controller` and `kustomize-controller`. There is **no helm-controller**, so the
  overlays strip every `HelmRelease`/`HelmRepository`. Operators are installed with the Helm CLI, using the
  pinned values in `helm-values/`.
- Vault is the **shared** `https://vault.ba-ailab.com`. The overlays strip the in-cluster `vault` HelmRelease,
  so Vault is never installed twice.

## Live audit (2026-12-09)

| Node | Allocatable RAM | Used before rollout | Role |
|---|---|---|---|
| ai1-optiplex-tower-plus-7020 | 13.3 GiB | 72% (requests 58%, limits 128%) | Tenant-heavy. VELURA does **not** schedule here |
| kubernet1-optiplex-tower-plus-7020 | 12.8 GiB | 56% | VELURA workloads are pinned here (required nodeAffinity) |
| ip-172-31-9-210 | 1.9 GiB | 47%, NoSchedule taint | AWS etcd witness. Nothing is scheduled here |

Other findings:
- StorageClass: `local-path` only.
- No IngressClass, no Gateway API controller, no Traefik.
- No Prometheus Operator. The shared VictoriaMetrics and Grafana run in `observability`.

## Rollout order (as executed)

1. Namespaces, plus `LimitRange` and `ResourceQuota` memory guardrails (`overlays/namespaces`).
2. Zero-trust NetworkPolicies. This step also adds an ingress policy so the apiserver can reach the
   webhooks (ESO on 10250, Kyverno on 9443).
3. CRDs with no RAM cost: Gateway API v1.2.1 standard, and Prometheus Operator `ServiceMonitor`,
   `PrometheusRule`, and `PodMonitor` v0.78.2.
4. External Secrets Operator 0.10.5 (`helm-values/external-secrets-values.yaml`, about 200 MiB), then the
   `ClusterSecretStore` and `ExternalSecrets` (`overlays/secrets`).
5. Kyverno 3.3.4 (`helm-values/kyverno-values.yaml`, about 250 MiB). Only the admission and background
   controllers run. The resource webhooks select **only** namespaces labelled
   `velura.io/plane in (banking-core, risk-hotpath, streaming-data, aiops-agents)`. Then the 2 ClusterPolicies
   are applied (Cosign verifyImages and nonroot).
6. `overlays/observability-sec`: the OTel collector only. kube-prometheus-stack and Coroot are deferred
   because they are RAM-heavy, and the shared `observability` stack already provides metrics.
7. Once the GHCR images are pushed and Cosign-signed: `risk-hotpath`, `aiops-agents`, then `banking-core`,
   all at 1 replica each.

## Deferred (Phase 2, needs a RAM/storage decision)

- CloudNativePG: 3 × (50 Gi + 10 Gi WAL) on `local-path`, plus Barman to an aws-emulator that is not running.
- Strimzi Kafka KRaft, the Flink operator, `schema-registry`, and `outbox-s3-shipper`.
- Fineract and Keycloak in `banking-core`. The shared Keycloak in `auth` already exists.
- kube-prometheus-stack and Coroot eBPF.
- A Gateway API controller. Until a `traefik` GatewayClass exists, the ClusterIP Service
  `risk-hotpath/velura-scorer-gateway` routes 100% of traffic to the champion track, and the HTTPRoute
  canary weights and shadow mirroring stay inert.

## Vault admin actions (shared Vault, done by the Vault admin)

The Kubernetes auth mount `auth/kubernetes` exists. The role `external-secrets` does **not** exist, so the
ClusterSecretStore shows `InvalidProviderConfig: invalid role name "external-secrets"`.

```bash
# 1. Point the auth method at this cluster. kubernetes_host must be reachable FROM the Vault server.
#    Options: the k3s API on a Tailscale node IP (e.g. https://100.88.131.77:6443), if Vault is on the tailnet.
kubectl get cm kube-root-ca.crt -n observability-sec -o jsonpath='{.data.ca\.crt}' > k3s-ca.crt
vault write auth/kubernetes/config \
  kubernetes_host="https://100.88.131.77:6443" \
  kubernetes_ca_cert=@k3s-ca.crt \
  disable_local_ca_jwt=true
# (No token_reviewer_jwt is needed. The ESO SA has system:auth-delegator, so Vault reviews with the client JWT.)

# 2. Read-only policy and role.
vault policy write velura-eso-read - <<'EOF'
path "velura/data/*"     { capabilities = ["read"] }
path "velura/metadata/*" { capabilities = ["read", "list"] }
EOF
vault write auth/kubernetes/role/external-secrets \
  bound_service_account_names=external-secrets \
  bound_service_account_namespaces=observability-sec \
  policies=velura-eso-read audience=vault ttl=1h
```

KV v2 secrets expected under mount `velura/` (real values only; nothing here is fabricated):

| Path | Properties | Consumers |
|---|---|---|
| `velura/banking-core/cnpg` | `username`, `password`, `decision_dsn` | CNPG (Phase 2), auth-gateway |
| `velura/banking-core/iso8583` | `pan_hmac_secret` | paymentlab-iso8583-switch |
| `velura/banking-core/webhooks` | `lithic_hmac_secret`, `stripe_hmac_secret` | webhook-ingress |
| `velura/aws/barman-pitr` | `access_key_id`, `secret_access_key`, `ca_crt` | CNPG Barman (Phase 2) |
| `velura/aws/outbox-shipper` | `access_key_id`, `secret_access_key`, `ca_crt` | outbox-s3-shipper (Phase 2) |
| `velura/aws/evidence-readonly` | `access_key_id`, `secret_access_key` | aiops-agents |
| `velura/risk-hotpath/redis` | `password` | risk-hotpath |
| `velura/aiops-agents/langfuse` | `public_key`, `secret_key` | langfuse-bridge |
| `velura/aiops-agents/llm-shared` | `base_url`, `api_key`, `model` | agentgateway (shared Qwen 27B) |

Note: an ExternalSecret becomes Ready only when **every** path it references exists. For example,
`banking-core-credentials` also needs `aws/barman-pitr`.
