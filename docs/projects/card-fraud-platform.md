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

## Verification

```bash
# Debezium connector + task RUNNING
kubectl -n card-fraud exec deploy/velura-debezium-connect -- \
  curl -s http://localhost:8083/connectors/velura-core-banking-cdc/status

# Bronze row counts via Trino (expected 3837/2000/2610/300/63/613)
# or via Semaphore template "Verify card-fraud lakehouse tables"
```

Live CDC test performed: inserting and deleting a temporary customer produced
`__op=c, __deleted=false` and `__op=d, __deleted=true` records in
`velura.cdc.core-banking.public.customers`, landed in
`lakehouse.card_fraud.core_banking_customers`, and was cleaned up with Trino
`DELETE` (table back to 3837 rows).
