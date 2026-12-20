# Velura Data Platform — diagram-as-code suite

Every diagram below encodes the **same** architecture (live state on
2026-12-20, commit `999a332`). `velura-data-platform.html` (one level up) is the
primary interactive canvas; this folder holds the portable sources for docs, CI,
whiteboarding and regeneration.

| Tool | Source | How to render / open |
| --- | --- | --- |
| **Professional reference style** | `../banking-fraud-platform.html`, `mermaid/banking-fraud-platform.mmd` | Layered producer → DataOps → consumer canvas in the style of the supplied reference image |
| **Interactive (self-contained)** | `../velura-data-platform.html` | Open in any browser — no CDN, no build step (pan/zoom, layer filter, click nodes) |
| **React Flow / xyflow** | `reactflow/index.html` | Open in a browser with Internet (React Flow v12 via esm.sh); same data from `architecture.json` |
| **Mermaid** | `mermaid/velura-data-platform.mmd`, `mermaid/tonomyx-learned.mmd`, `mermaid/dataops-contract-flow.mmd` | GitHub/VS Code preview, `mermaid.live`, or `npx @mermaid-js/mermaid-cli -i in.mmd -o out.svg` |
| **Excalidraw** | `excalidraw/velura-data-platform.excalidraw` | Open at excalidraw.com → Open; or convert the Mermaid source with `@excalidraw/mermaid-to-excalidraw` |
| **D2** | `d2/velura-data-platform.d2`, `d2/tonomyx-learned.d2` | `d2 --layout elk d2/velura-data-platform.d2 out.svg` (terrastruct/d2) |
| **LikeC4** | `likec4/velura.c4` | `npx likec4 start likec4` (or `likec4 build -o out`) |
| **Draw.io / Next AI Draw.io** | `drawio/velura-data-platform.drawio` | Open in diagrams.net / draw.io desktop / VS Code Draw.io extension; editable mxGraph XML |
| **PlantUML / C4 style** | `plantuml/velura-data-platform.puml`, `plantuml/tonomyx-learned.puml` | `plantuml -tsvg *.puml` or plantuml.com (no external includes needed) |
| **mingrammer diagrams** | `mingrammer/generate.py` | `pip install diagrams` + Graphviz `dot`, then `python generate.py` |
| Shared data | `architecture.json` | Nodes/edges/essence/evidence consumed by the HTML, React Flow, Excalidraw and Draw.io generators |

The legacy entry points `../data-platform.{mmd,d2,puml,py}` are copies of the
Velura sources for backward compatibility.

## What is different from the reference learned from tonomyx / ba-ailab

The reference (`mermaid/tonomyx-learned.mmd`, `d2/tonomyx-learned.d2`,
`plantuml/tonomyx-learned.puml`) is a typical enterprise data platform:
GitLab IaC + Flux/Argo, data contracts generated into topics/schemas/connectors/
DAGs with CI drift checks, Kafka + Schema Registry + Connect + Flink, Iceberg
lakehouse with Hive/REST catalog, Trino + dbt, Airflow, MLflow/KFP/KServe,
catalog/lineage, Vault/ESO, policy guardrails and tenant isolation.

| Capability | tonomyx / ba-ailab (learned) | Velura (implemented) | Status |
| --- | --- | --- | --- |
| IaC / GitOps | GitLab + Flux/Argo | GitHub `velura-platform-iac-gitops` + vendored `ctx` context-as-code + Flux fleet (per-project controllers, least-privilege tenant SA) | ✅ equivalent, GitHub-based |
| Contracts → topics/schemas/sinks/DAGs | Contract generator + CI `--check` | `contracts/banking.yaml` → `contracts.py --generate/--check` → 8 KafkaTopic CRs, 8 JSON schemas, 7 Iceberg sink configs, dbt sources; attached to `streaming-kafka` overlay | ✅ closed |
| Streaming | Kafka + Schema Registry + Connect + Flink | Strimzi Kafka KRaft 3 brokers RF3, Schema Registry 7.7.0, Flink CEP, Kafka Connect `velura-iceberg-sink` + 7 connectors, Redpanda Console Kafka UI | ✅ closed (verified end-to-end) |
| Lakehouse | S3 + Iceberg + Hive/REST catalog + Trino + dbt | SeaweedFS S3 `s3://lakehouse` + Hive Metastore 3.1.3/PG16 (S3A via ESO-rendered `hive-site.xml`) + Trino 468 native S3 + dbt-trino 1.12 CronJob | ✅ closed (dbt `PASS=5 ERROR=0`, marts queryable) |
| Orchestration / ML | Airflow, MLflow, KFP, KServe | Airflow 2.10.5 + git-sync DAGs, MLflow 2.19 + backup, KFP 2.5 + weekly fraud-train CronJob, scorers champion/canary/shadow, aiops-agents | ✅ equivalent; KServe controller present |
| Catalog & lineage | DataHub/OpenMetadata | DataHub v1.10 (GMS/frontend/OpenSearch/MySQL) + sync CronJob, running under PSA restricted | ✅ |
| Security | Vault/ESO, policy guardrails, tenant isolation | Vault + ESO (per-namespace stores/policies), Kyverno cosign verify, 4 ValidatingAdmissionPolicies, tenant RBAC, PSA `restricted` on data-platform/datahub/kserve/kubeflow/velura-sim | ✅ (guard label intentionally omitted on ML namespaces to allow the kubeflow `mlflow` ExternalName alias) |
| Observability | Metrics/logs/alerts/SLOs | VictoriaMetrics, foundation vmalert + dedicated `vmalert-data-platform` consuming ConfigMap `velura-data-platform-alert-rules` owned by the data-platform repo, Alertmanager, Grafana/Loki/Alloy | ✅ alert rules migrated; legacy duplicate group in old repo still evaluated until retired |
| Multi-cluster / cloud | Managed cloud services | Single 3-node k3s cluster (2 workers + AWS witness), local-path PVC + SeaweedFS S3, single replicas for Trino/HMS/Airflow/MLflow | ⚠️ capacity-bound, not HA for stateful services |

## Service essence (one line each)

- **Contracts generator** — one YAML contract drives topic, schema, Iceberg sink and dbt source; CI `--check` fails on drift.
- **Strimzi Kafka (KRaft)** — 3 brokers, RF3/minISR2, 8 contract topics; the event backbone.
- **Schema Registry** — registers the 8 contract JSON schemas for compatibility.
- **Flink CEP** — ATO pattern detection from `app_events_replay` into `ato.alerts.cep`.
- **Kafka Connect Iceberg sink** — 7 connectors commit events into Iceberg (`iceberg.control.commit.interval-ms=30000`, worker `offset.flush.interval.ms=10000` so control consumers keep polling).
- **SeaweedFS S3** — `s3://lakehouse` object store for Parquet/metadata and backups.
- **Hive Metastore** — Iceberg catalog over Postgres; warehouse `s3a://lakehouse/warehouse`, S3A credentials injected via ESO template secret (never in Git).
- **Trino** — Iceberg `lakehouse` catalog with native S3 filesystem; SQL for dbt and ad-hoc queries.
- **dbt-trino CronJob** — `velura-dbt-banking` (git-sync + dbt `build`) builds `analytics.stg_transactions`, `analytics_banking_marts.card_txn_daily`, `fact_transaction_enriched` and runs 5 tests.
- **Airflow** — orchestration; DAGs synced from this repo by a `git-sync-dags` sidecar.
- **DataHub** — catalog, search and lineage; GMS/frontend/OpenSearch/MySQL all compliant under PSA restricted.
- **vmalert-data-platform** — evaluates `DataPlatformJobFailed`, `DataPlatformCronJobStale`, `DataPlatformWorkloadUnavailable` from the repo-owned ConfigMap.
- **Admission Guard / Kyverno** — host allowlist, ClusterIP-only Services, signed images in zero-trust namespaces.
- **PSA restricted** — enforced on data-platform, datahub, kserve, kubeflow, velura-sim; 0 non-compliant workload templates; `psa-workloads` overlay patches the external cache-deployer and redis Deployments.

## Remaining gaps (also shown in the HTML side panel)

1. KFP runtime workflow pods (Argo pods generated at pipeline run time) have not been exercised after enforcing `restricted` on `kubeflow`; next weekly run should confirm step containers get compliant securityContexts.
2. Legacy `velura-data-platform` rule group still exists in the foundation `velura-alert-rules` ConfigMap (Velura-Angular repo) until that overlay is retired; identical labels let Alertmanager dedupe.
3. Kubeflow upstream manifests are not in this repo; a reinstall would drop the `cache-deployer-deployment` PSA patch until Flux re-applies `velura-psa-workloads`.
4. Stateful services run single replica (Trino, HMS, Airflow, MLflow) due to RAM (kubernet1 ~11.5/15 GiB used); kubernet1 had a transient load/NotReady incident 17:26–17:38 UTC on 2026-12-20, recovered.
5. Zero-replica legacy workloads left untouched (no resource usage): `ai-staging/ai-worker`, `odoo-verify/*`, `velura-staging/*`, `video-studio/comfyui`, `banking-core/apache-fineract|keycloak`, `observability/dcgm-exporter`, `velura-sim/batch-medallion`.
