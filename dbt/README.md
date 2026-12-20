# dbt project — banking (dbt-trino)

Scaffold for transformations on the Velura lakehouse (dbt on Trino, following the
ba-ailab `data-dbt` pattern). **Runtime is gated**: Trino + Hive Metastore are not
deployed yet because the nodes are at 81–88% memory (see gap register in
`specs/005-velura-runtime/data-platform-architecture.md` §10).

What exists and is verified in CI:

- `dbt/models/sources.yml` — **generated** from `contracts/banking.yaml` by
  `scripts/data-contracts/contracts.py` (silver/gold datasets of the banking product).
- `dbt/models/staging/stg_transactions.sql` — staging view over `stg_transactions`.
- `dbt/models/marts/banking/*.sql` — marts + schema tests (`txn_date`, `txn_count`).
- `dbt/profiles.yml` — env-driven trino profile (`DBT_TRINO_HOST`, `DBT_TRINO_USER`,
  `DBT_TRINO_PASSWORD`, `DBT_TRINO_CATALOG`), no secrets committed.

When Trino + Hive Metastore (or Iceberg REST catalog) are deployed:

```bash
export DBT_PROFILES_DIR=$PWD/dbt DBT_TRINO_HOST=trino.data-platform.svc.cluster.local \
       DBT_TRINO_USER=svc_dbt DBT_TRINO_PASSWORD=... DBT_TRINO_CATALOG=lakehouse
dbt build --select tag:banking
```

Required follow-ups (tracked in the gap register):

1. Deploy Trino coordinator + Hive Metastore (≈1.5–2 GiB RAM) or add a node first.
2. Point the `lakehouse` catalog at MinIO Delta tables (or migrate to Iceberg + REST catalog).
3. Add a `dbt build` CronJob/Airflow task and alert on failure (`DataPlatformJobFailed`).
