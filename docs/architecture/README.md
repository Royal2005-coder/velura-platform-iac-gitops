# Velura Data Platform — diagram-as-code sources

`velura-data-platform.html` is the primary deliverable: a self-contained interactive
canvas (clickable nodes, animated data flow, gap overlay). It has no external
dependencies and opens directly in any browser.

The sources below encode the same architecture in diagram-as-code formats for
CI/docs/regeneration:

- `data-platform.mmd` — Mermaid `architecture-beta` (renders in GitHub Markdown,
  VS Code, mermaid.live; can be converted to Excalidraw via
  `@excalidraw/mermaid-to-excalidraw`).
- `data-platform.d2` — D2 (terrastruct/d2) for high-quality static SVG/PNG:
  `d2 --layout elk data-platform.d2 data-platform.svg`.
- `data-platform.py` — mingrammer/diagrams (Python) skeleton for a cloud/icon
  style diagram (`pip install diagrams && python data-platform.py`).
- `data-platform.puml` — PlantUML + C4-PlantUML style component diagram.

## Reading the architecture

| Layer | Components | Essence |
| --- | --- | --- |
| L1 Edge | Cloudflare Tunnel ×2, oauth2-proxy ×7, Keycloak, Traefik/HTTPRoute | One public entry, SSO role `developer`, no NodePort/LoadBalancer |
| L2 GitOps | GitHub IaC repo, Flux fleet (system/data-platform/banking/aiops), Vault+ESO, Kyverno, Admission Guard | Git is the source of truth; each project has its own controllers |
| L3 Streaming | Strimzi Kafka KRaft (3 nodes, RF3/minISR2), 8 KafkaTopic CRs, Schema Registry 7.7.0 (8 JSON schemas), Flink CEP, Data Contracts generator | Event backbone + contracts-as-code |
| L4 Batch/ML/Catalog | Airflow 2.10.5, MLflow 2.19.0, Kubeflow Pipelines 2.5.0, MinIO, batch medallion, DataHub v1.10 + sync CronJob, backup CronJobs, dbt scaffold (Trino gated) | Batch, model lifecycle, catalog/lineage, recovery |
| L5 Serving | banking-core, risk-hotpath, scorers champion/canary/shadow, bankops-serving, aiops-agents+litellm, Velura shop | Hot path fraud scoring and AIOps |
| L6 Observability | VictoriaMetrics, vmalert (25 production + 3 data-platform rules), Alertmanager, Loki/Alloy, Grafana/BankOps, host timers | Metrics, alerts, logs, dashboards |
| L7 Foundation | k3s nodes (kubernet1, ai1, aws), Vault, local-path PVC + S3, cert-manager | Capacity, secrets custody, storage, TLS |

## Status of previously open gaps (2026-12-20)

Closed in the IaC repo (`velura-platform-iac-gitops`):

1. **Admission guard** — 4 ValidatingAdmissionPolicy + bindings in `k8s/policies/tenant-guard.yaml` (Ingress/HTTPRoute/Certificate host allowlist `*.royalai.dev`, Services must be ClusterIP); verified deny/allow with server dry-run.
2. **Tenant RBAC** — ServiceAccount `flux-data-platform` + least-privilege ClusterRoles/RoleBindings in `k8s/flux-fleet/tenants/data-platform.yaml`; all data-platform Kustomizations run as this SA.
3. **NetworkPolicy `datahub`** — `k8s/network-policies/datahub-netpol.yaml` (`datahub-allow-matrix`), verified catalog sync job still succeeds.
4. **Pod Security labels** — `velura.io/guard: enforced` + restricted warn/audit on data-platform/datahub; `warn`/`audit` restricted labels added where pods are not yet compliant (enforce remains gated).
5. **Secrets via ESO** — `airflow-secrets`, `ghcr-pull` (data-platform + datahub), `datahub-admin-credentials`, `alertmanager-config` synced from Vault kv `velura` through per-namespace ClusterSecretStores `velura-data-platform|datahub|observability` (`k8s/data-platform/10-external-secrets.yaml`, `helm-values/velura-vault/{configure,stores}.sh`). DataHub default `datahub:datahub` (JAAS `user.props`) disabled; native admin `datahub-admin@royalai.dev` holds Admin role, password only in Vault.
6. **Per-component Kustomizations + DAG git-sync** — `velura-data-platform-{core,airflow,mlflow,kfp,backup,catalog,datahub-sync}`, `velura-kafka`, `velura-schema-registry`, `velura-streaming-operator` (`k8s/flux-fleet/syncs/data-platform.yaml`, overlays under `k8s/clusters/velura/overlays/`). DAGs live in `airflow/dags/*.py`; Airflow runs a `git-sync-dags` sidecar (v4.3, 60s period).
8. **Alert rules** — data-platform group mirrored in `observability/alert-rules/velura-data-platform.yaml`, validated by `scripts/alert-rules/check.py` (CI) and unit-tested in `tests/test_alert_rules.py`.

Still open / intentionally gated:

- **Trino + Hive Metastore + dbt runtime** (RAM-gated: nodes ~80-88% memory; dbt scaffold + generated sources ready in `dbt/`).
- **Kafka Connect Iceberg sink** (topic CRs + contracts exist; sink deployment gated on memory).
- Pod Security `enforce: restricted` for data-platform/datahub/kubeflow/kserve/velura-sim (current pods are not yet restricted-compliant; warn/audit labels only).
- Alert rule ConfigMap is still rendered by the foundation observability overlay; the repo copy is tested in CI and should become the deployed source when the observability Kustomization is migrated.
