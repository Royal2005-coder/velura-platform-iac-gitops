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

## Gaps still open (see also `specs/005-velura-runtime/data-platform-architecture.md` §10)

1. Admission guard (ValidatingAdmissionPolicy: host allowlist + ClusterIP-only Services).
2. Tenant RBAC: ServiceAccount + least-privilege RoleBindings for Flux project Kustomizations.
3. NetworkPolicy for namespace `datahub`.
4. Pod Security labels (`warn`/`audit` restricted) on datahub, data-platform, kubeflow, kserve, velura-sim.
5. Secrets into ESO/GitOps (alertmanager-config, airflow-secrets, ghcr-pull); rotate DataHub admin password.
6. Per-component Kustomizations and Airflow DAG repo + git-sync.
7. Trino + Hive Metastore runtime (dbt scaffold already in repo, gated on memory).
8. Kafka Connect Iceberg sink; alert rule unit tests and ownership in the IaC repo.
