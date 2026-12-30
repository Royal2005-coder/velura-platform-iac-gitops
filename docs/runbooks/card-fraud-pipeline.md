# Runbook — card-fraud-platform lakehouse pipeline (project #1)

Alert and pipeline reference for `card_fraud_pipeline`, `velura_housekeeping` and the
card-fraud CDC lakehouse (bronze → silver → gold).

## Topology

```
PostgreSQL core_banking ──Debezium──▶ Kafka velura.cdc.core-banking.public.*
        ──Iceberg sink──▶ lakehouse.card_fraud.core_banking_* (bronze, append-only)
        ──dbt silver──▶ lakehouse.analytics_card_fraud_silver.silver_* (deduped, tombstones removed)
        ──dbt gold────▶ lakehouse.analytics_card_fraud_gold.dim_*/fct_*/mart_*/v_customers_masked
        ──DataHub─────▶ catalog + lineage (bronze → silver → gold)
```

| Component | Where | Schedule |
|---|---|---|
| `velura-core-banking-cdc` Debezium connector | `card-fraud/velura-debezium-connect:8083` | streaming |
| Iceberg sink connectors | `streaming-data/velura-iceberg-sink-connect:8083` | streaming |
| dbt `velura-dbt-banking` (all models) | CronJob `data-platform` | 02:15 ICT daily |
| `card_fraud_pipeline` | Airflow DAG | 03:00 ICT daily |
| `card_fraud_cdc_health` | Airflow DAG | every 30 min |
| `velura_housekeeping` | Airflow DAG | every 30 min |

## Alerts

### CardFraudPipelineFailed
1. Open the failed task log in Airflow (`card_fraud_pipeline` → run → task).
2. `ensure_cdc_running` / `check_cdc_sources`: the DAG already calls
   `POST /connectors/velura-core-banking-cdc/restart?includeTasks=true&onlyFailed=true` and polls up
   to 120s before failing. If it still fails check `kubectl -n card-fraud get pods` and
   `curl http://velura-debezium-connect.card-fraud:8083/connectors/velura-core-banking-cdc/status`.
   `wait_trino_ready` polls `http://trino.data-platform.svc.cluster.local:8080/v1/info` until
   `starting=false` (300s budget); if it times out check the Trino coordinator pod events/memory.
   `extract_table`: bronze table empty or Trino query error - inspect the query in Trino.
3. `dbt_build_*`: the task log contains the last lines of the dbt Job log. Reproduce with
   `kubectl -n data-platform create job --from=cronjob/velura-dbt-banking dbt-debug-$(date +%s)`
   or run the model query in Trino (`/v1/statement`, user `svc_airflow`).
4. `dq_gate`: the exception lists the failed checks (customers/disputes/cards reconciliation or
   PII mask view). Compare counts in bronze (`lakehouse.card_fraud`) vs silver/gold
   (`lakehouse.analytics_card_fraud_silver|gold`). Most common cause: bronze empty or a
   contract change in the CDC payload.
5. Re-run the failed run: Airflow UI → Clear tasks (or `airflow tasks clear card_fraud_pipeline -t <task>`).

### DataPlatformWeeklyJobStale
Weekly CronJobs (`velura-bank-fraud-train`, schedule `0 2 * * 0`) are excluded from the daily
`DataPlatformCronJobStale` alert and covered by their own weekly threshold (8 days). Check
`kubectl -n kubeflow get cronjob velura-bank-fraud-train` and the last KFP run.

### CardFraudPipelineSlaMiss
A stage exceeded its SLA (source check 10m, extract 10m, silver 25m, gold 25m, gate 10m,
catalog 10m). Check node memory (`kubectl top nodes`), Trino queue and the dbt Job events
(`kubectl -n data-platform describe job -l app=velura-dbt-airflow`).

### CardFraudModelDrift
Raised by `velura_housekeeping.drift_alert` when `drift-api /v1/drift` reports
`feature_psi > 0.2` or classification leaves `HEALTHY`.
1. `kubectl -n risk-hotpath exec deploy/drift-api -- curl -s localhost:8002/v1/drift`.
2. Compare feature distributions with the training baseline (MLflow run of `velura_bank_fraud_train`).
3. Decide: retrain (KFP `velura-bank-fraud-train` weekly) or roll back champion alias in MLflow.
4. The alert resolves automatically on the next healthy drift report.

## Housekeeping

* `ttl_cleanup_pods` deletes pods that are `Succeeded` > 24h, `Failed` > 6h or `Unknown` > 2h in
  `velura-sim`, `data-platform`, `kubeflow`, `datahub`. Running pods are never touched.
* `cronjob_policy_audit` fails when an active CronJob does not use `concurrencyPolicy: Forbid`
  or lacks `backoffLimit`.

## CDC semantics (why the SQL looks like this)

* Bronze is append-only: deletes arrive as `__op = 'd'` rows and updates as new rows.
* `__deleted` is a varchar added by the Iceberg sink only on tables that saw a delete; on snapshot
  rows it is the empty string. Always normalise:
  `coalesce(nullif(lower(trim(__deleted)), ''), 'false') = 'true'` **and** `__op <> 'd'`.
* Deduplicate on the business key with
  `row_number() over (partition by key order by __ts_ms desc, <table>_ts desc, op_priority desc)`.
* Customers snapshot was replayed 1–3 times; latest version wins (e.g. `cust_002a1810` current city = Bac Ninh).
