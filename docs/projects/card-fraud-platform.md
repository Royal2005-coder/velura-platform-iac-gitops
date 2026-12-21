# Project #1 — card-fraud-platform (banking) on the Velura data platform

`card-fraud-platform` (upstream: `cvinhnguyen/card-fraud-platform`) is the first
banking project running end-to-end on the Velura k3s data platform. The
production-style core banking PostgreSQL database is the source of truth;
Debezium streams its changes through Kafka into the Iceberg lakehouse, and
Ansible Semaphore operates the pipeline.

## Architecture

```
core-banking-db (PostgreSQL 16, logical WAL, ns card-fraud)
        │  pgoutput replication slot velura_core_banking
        ▼
velura-debezium-connect (Debezium Connect 2.7.3.Final, ns card-fraud)
        │  ExtractNewRecordState unwrap: __op, __ts_ms, __deleted
        │  topics: velura.cdc.core-banking.public.<table> (3p, RF3, minISR2)
        ▼
Kafka (Strimzi, ns streaming-data) ──► Schema Registry (14 subjects)
        │
        ▼
velura-iceberg-sink-connect (6 KafkaConnector iceberg-cdc-*)
        │  Iceberg schema lakehouse.card_fraud
        ▼
Trino (lakehouse.card_fraud.core_banking_*) ──► dbt / Airflow DAG card_fraud_cdc_health
                                                └─► DataHub (contracts sync)
Ansible Semaphore (ns data-platform, https://ansible.royalai.dev)
        └─ register / verify Debezium and lakehouse tables
```

## Components (GitOps, Flux)

| Area | Manifests |
| --- | --- |
| Namespace (PSA restricted, guard enforced) | `k8s/namespaces/psa-workload-namespaces.yaml` |
| Core banking DB, seed job, Debezium worker, internal topics, connector job | `k8s/card-fraud/01..05-*.yaml` |
| Overlay + Flux sync + tenant RBAC | `k8s/clusters/velura/overlays/card-fraud`, `k8s/flux-fleet/syncs/data-platform.yaml` (`velura-card-fraud`), `k8s/flux-fleet/tenants/data-platform.yaml` |
| Contracts, generated topics/datasets/subjects | `contracts/card-fraud.yaml`, `contracts/generated/*` |
| CDC JSON schemas | `k8s/streaming-data/schemas/velura.cdc.core-banking.public.*-value.json` |
| Iceberg sink connectors | `k8s/streaming-data/kafka-connect-cdc-iceberg.yaml` |
| Network policies | `k8s/network-policies/card-fraud-netpol.yaml`, `streaming-data-netpol.yaml` |
| Ansible Semaphore + SSO proxy | `k8s/data-platform/15-ansible-semaphore.yaml`, `04-oauth2-proxy.yaml` |
| Ansible playbooks | `automation/ansible/` |
| Airflow health DAG | `airflow/dags/card_fraud_cdc_health.py` |
| DataHub sync | `scripts/datahub-sync/sync.py` (`CARD_FRAUD_DATASETS`, 6 CDC topics) |

Secrets come from Vault via External Secrets: `velura/card-fraud/core-db`
(DB credentials), `velura/data-platform/ansible` (Semaphore admin and cookie
keys), `velura/data-platform/ghcr-pull`. The Debezium connector config keeps
`${env:CORE_DB_PASSWORD}` and resolves it through
`CONNECT_CONFIG_PROVIDERS=env` (the Debezium entrypoint only maps `CONNECT_*`
env vars into `connect-distributed.properties`).

## Source tables and bronze mirror

Snapshot (`snapshot.mode=initial`, `snapshot.locking.mode=none`) is seeded from
the upstream generator (`scale 0.02`), loaded idempotently by the
`core-banking-seed` Job (`ghcr.io/royal2005-coder/card-fraud-seed:1.0.0`).

| Source table | Rows | Bronze table (`lakehouse.card_fraud`) |
| --- | ---: | --- |
| `public.customers` | 3837 | `core_banking_customers` |
| `public.accounts` | 2000 | `core_banking_accounts` |
| `public.cards` | 2610 | `core_banking_cards` |
| `public.merchants` | 300 | `core_banking_merchants` |
| `public.ref_province_mapping` | 63 | `core_banking_ref_province_mapping` |
| `public.disputes` | 613 | `core_banking_disputes` |

CDC semantics: `ExtractNewRecordState` with `add.fields=op,ts_ms` (prefix `__`)
and `delete.handling.mode=rewrite` emits inserts/updates/deletes as `__op`
`r/c/u/d` with `__deleted=true|false` and no tombstones. Bronze tables are an
append-only CDC event log; downstream models deduplicate by primary key on the
latest `__ts_ms`. JSON schemas are open (`additionalProperties: true`) so
`__deleted` validates without breaking BACKWARD compatibility.

## Operational notes

- **PostgreSQL node placement**: `core-banking-db` is pinned to
  `ai1-optiplex-tower-plus-7020` (kernel 5.15). On the kubernet1 node
  (kernel 7.0) PostgreSQL 16 with `capabilities: drop [ALL]` fails on
  `pg_ctl` signalling during initdb.
- **`card_fraud` Iceberg namespace**: created through Trino by
  `lakehouse-bootstrap` (`CREATE SCHEMA IF NOT EXISTS lakehouse.card_fraud`).
  Iceberg Connect's own `createNamespace` fails because the Hive Metastore
  lacks the `s3://` filesystem (Trino registers it with the catalog's `s3a`
  warehouse location).
- **Clean re-snapshot**: delete connector via Connect REST, drop slot and
  publication, truncate the 6 delete-policy CDC topics with
  `kafka-delete-records.sh`, stop the Debezium worker, delete and let Strimzi
  recreate the compacted internal topics (`velura-debezium-offsets`,
  `-status`, `-configs`), restart the worker, then re-run
  `debezium-register-connector`. Re-running the connector alone resumes from
  stored offsets.
- **Semaphore templates** (project `card-fraud-platform`):
  `Register Debezium connector`, `Verify Debezium CDC`,
  `Verify card-fraud lakehouse tables` (uses
  `automation/ansible/files/trino_count.py` to follow Trino `nextUri` paging).
  Trino's network policy admits the `ansible-semaphore` pod.

## Admin access (SSO + local app logins)

All public UIs are behind Keycloak SSO (realm `velura`, client `oauth2-proxy`).
Use the realm user `admin` (`admin@royalai.dev`, roles `super_admin` +
`developer`) for SSO; the client has explicit redirect URIs for every host
(`https://<host>/oauth2/callback` — wildcard `*.royalai.dev` does not work in
Keycloak). The SSO password is stored in Vault kv `velura/auth/sso-admin`
(keys `username`, `email`, `password`). Verified end-to-end logins (200) for:

| Host | Shows project #1 |
| --- | --- |
| https://ansible.royalai.dev | Semaphore project `card-fraud-platform`, 3 templates |
| https://kafka.royalai.dev | 6 CDC topics `velura.cdc.core-banking.public.*` |
| https://airflow.royalai.dev | DAG `card_fraud_cdc_health` (active, `*/30 * * * *`) |
| https://datahub.royalai.dev | 14 Kafka topics + `card_fraud` bronze datasets |
| https://mlflow.royalai.dev | MLflow tracking |
| https://kubeflow.royalai.dev | Kubeflow Pipelines |

Apps with their own login layer (after SSO): Airflow `admin` and Semaphore
`admin` passwords are in Vault `velura/data-platform/airflow` and
`velura/data-platform/ansible` (keys `admin-password`); DataHub native admin
`datahub-admin@royalai.dev` is in Vault `velura/datahub/admin` (DataHub token
auth is off, so the UI normally needs no second login). `oauth2-proxy-ansible`
needs egress to `ansible-semaphore:3000` in `platform-auth-proxies`.

## DataHub catalog governance

`scripts/datahub-sync/sync.py` (CronJob image
`ghcr.io/royal2005-coder/velura-datahub-sync:1.0.7`) is the single catalog
publisher for project #1. It registers **11 data platforms** — velura, kafka, mlflow,
trino, hive, s3, dbt, airflow, git, spark and flink — and publishes:

- `card-fraud-platform` domain + tag; ownership on all 12 project #1 datasets
  (6 bronze Iceberg tables + 6 CDC Kafka topics) plus the MLflow model;
- the Airflow DAG `card_fraud_cdc_health` as a **dataFlow** and its task
  `check_card_fraud_cdc` as a **dataJob** with all 12 datasets as inputs;
- the dbt model `card_fraud.stg_transactions` with lineage to the batch
  silver `stg_transactions` table;
- the GitOps repository `Royal2005-coder/velura-platform-iac-gitops` as a
  dataset (branch `main`, Flux delivery);
- the S3 container `s3://velura-lakehouse` holding the Iceberg tables, and
  query-engine/catalog/storage properties on each bronze table:
  `trino` / `hive` / `s3`.

DataHub metadata-service auth is disabled behind the SSO edge, so
`{me{corpUser{urn}}}` resolves to `urn:li:corpuser:__datahub_system`; that
actor and `admin` are both owners, which is why "Your Assets" is populated.
Verified after the 1.0.7 sync: `owners=__datahub_system` → 12, `owners=admin`
→ 12, `domains=card-fraud-platform` → 12, `tags=card-fraud-platform` → 14,
and GMS reports 2 dataFlows (Airflow + Flink), 2 dataJobs, 1 tag, 1 container,
1 dbt model and 1 Git repo.

**Lineage fix (1.0.7):** each Kafka CDC topic is now connected to its Iceberg
bronze table with `upstreamLineage`. The earlier version used the bronze table
name (`velura.cdc.core-banking.public.core_banking_customers`) instead of the
real topic (`...public.customers`), so the lineage tab looked empty. The
`cdc_topic_urn()` helper strips the `core_banking_` prefix; GMS now returns
`velura.cdc.core-banking.public.customers → core_banking_customers` as a
`DownstreamOf` edge.

**Honest status of the remaining engines:** PySpark batch medallion jobs are
real (`simulation/batch/transform.py`) and the catalog lineage snapshot comes
from their OpenLineage events, but there is no long-running Spark cluster.
Flink CEP runs as an **embedded Flink SQL client** in `simulation/stream/run.sh`
against production Strimzi Kafka; the Flink Kubernetes Operator HelmRelease
exists in GitOps but is not applied. DataHub therefore registers the real
execution mode (flink platform + `velura_ato_cep` flow + `ato_cep` job with
`velura.app.events → velura.ato.alerts.cep` lineage), not a fake operator.

## Verification

```bash
# Debezium connector + task RUNNING
kubectl -n card-fraud exec deploy/velura-debezium-connect -- \
  curl -s http://localhost:8083/connectors/velura-core-banking-cdc/status

# Airflow DAG: unpaused, scheduled/manual runs success
kubectl -n data-platform exec deploy/airflow -c airflow -- airflow dags list | grep card_fraud
kubectl -n data-platform exec deploy/airflow -c airflow -- airflow dags list-runs -d card_fraud_cdc_health

# Bronze row counts via Trino (expected 3837/2000/2610/300/63/613)
# or via Semaphore template "Verify card-fraud lakehouse tables"
```

Live CDC test performed: inserting and deleting a temporary customer produced
`__op=c, __deleted=false` and `__op=d, __deleted=true` records in
`velura.cdc.core-banking.public.customers`, landed in
`lakehouse.card_fraud.core_banking_customers`, and was cleaned up with Trino
`DELETE` (table back to 3837 rows).

### Production-like stream replay (Flink CEP)

`simulation/stream/run.sh` was rerun against production Strimzi Kafka on
2026-12-21. It sent 17,519 + 12,481 = **30,000** app events to
`app_events_replay`, consumed them with the embedded Flink SQL CEP job,
restored the checkpoint across a broker/pod restart, and produced **147**
alerts (takeover 18, blocked_takeover 83, split_transfers 46) with
`session_mismatches: 0`. Kafka group `ato_cep` shows `CURRENT-OFFSET=30000`,
`LOG-END-OFFSET=30000`, `LAG=0`, and
`ato_alerts_cep --from-beginning` returns real alert JSON. The Flink flow/job
is registered in DataHub as `velura_ato_cep / ato_cep`.

## Full platform completion (M1 close-out)

The architecture diagram in `docs/projects/card-fraud-platform-overview.png` is
now fully reflected in the Velura GitOps manifests:

| Layer | Component | Manifest | Status |
|-------|-----------|----------|--------|
| Data | CDC (Debezium) | `k8s/card-fraud/*` | Live |
| Data | Kafka + Schema Registry | `k8s/streaming-data/*` | Live |
| Data | Iceberg lakehouse + Trino | `k8s/data-platform/11-lakehouse.yaml`, `13-lakehouse-bootstrap.yaml` | Live |
| Data | dbt silver/gold | `k8s/data-platform/12-dbt.yaml` | Live |
| Data | Airflow health DAG | `airflow/dags/card_fraud_cdc_health.py` | Live |
| Data | **Feast feature store** | `k8s/data-platform/16-feast.yaml` | Added |
| Data | **JupyterLab notebooks** | `k8s/data-platform/17-jupyter.yaml` | Added |
| ML | MLflow registry | `k8s/data-platform/01-mlflow.yaml` | Live |
| ML | Kubeflow training | `k8s/data-platform/07-kfp-train-schedule.yaml` | Live |
| ML | KServe ONNX scorer (champion/shadow/canary) | `k8s/risk-hotpath/scorer-deployments.yaml` | Live |
| ML | Fraud scoring API | `k8s/risk-hotpath/core-services.yaml` | Live |
| ML | Drift API + decision journal | `k8s/risk-hotpath/core-services.yaml` | Live |
| Agents | Agent gateway | `k8s/aiops-agents/agentops-services.yaml` | Live |
| Agents | Read-only MCP tool server | `k8s/aiops-agents/agentops-services.yaml` | Live |
| Agents | **Coordinator agent** | `k8s/aiops-agents/agent-platform.yaml` | Added |
| Agents | **Data agent** | `k8s/aiops-agents/agent-platform.yaml` | Added |
| Agents | **Support chat API** | `k8s/aiops-agents/agent-platform.yaml` | Added |
| Agents | **Qdrant vector store** | `k8s/aiops-agents/agent-platform.yaml` | Added |

### New agent platform services

- **Coordinator** (`coordinator.aiops-agents:8080`) classifies support questions
  into `data_query` or `knowledge` intent and calls either the data-agent or the
  existing `velura-readonly-mcp` knowledge tool.
- **Data Agent** (`data-agent.aiops-agents:8080`) answers data questions by
  querying Trino (`lakehouse.card_fraud`), MLflow experiments, and the fraud
  scoring API (`scoring-api.risk-hotpath:8000`).
- **Support Chat** (`support-chat.aiops-agents:8080`) is the public-facing chat
  endpoint for support staff; it forwards to the coordinator.
- **Qdrant** (`qdrant.aiops-agents:6333`) provides the vector store for future
  RAG over policy documents and runbooks.

### Network policy updates

- `k8s/network-policies/aiops-agents-netpol.yaml` now allows egress from
  aiops-agents to the scoring API (8000), Trino (8080), MLflow (5000) and
  Feast (6566), plus internal Qdrant ports (6333/6334).
- `k8s/network-policies/risk-hotpath-netpol.yaml` now allows ingress from
  data-platform to `feast-redis:6379` and from aiops-agents to
  `scoring-api:8000`.

### Source code & images

Agent service source code lives under `src/velura_agents/` with Dockerfiles.
Images are referenced as `ghcr.io/royal2005-coder/velura-{coordinator,data-agent,support-chat}:1.0.0`
and must be built/pushed before Flux reconciles the aiops-agents overlay.
