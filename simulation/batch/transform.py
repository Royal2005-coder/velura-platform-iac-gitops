"""Run the upstream DP1–3 transformations against the synthetic Parquet mirror."""
import json
from datetime import date
from pathlib import Path

from pyspark.sql import SparkSession, functions as F

import build_features as features
import build_gold_pyspark as gold
import build_labels as labels
import build_silver as silver
import ingest_bronze as bronze


RUN_ID = Path('/tmp/run-id').read_text()
SNAPSHOT = Path('/tables') / f'snapshot-{RUN_ID}'
bronze.BRONZE = f'{SNAPSHOT}/bronze'
silver.SILVER = f'{SNAPSHOT}/silver'
gold.DB, gold.ROOT = 'gold', f'{SNAPSHOT}/gold'
labels.PATH = f'{gold.ROOT}/label_transaction'
features.PATH = f'{gold.ROOT}/feat_card_txn_stats_daily'


def load_sources(spark):
    # Snapshot all export days together: the export_date directory key remains a column.
    sources = {name: f'core_banking/{name}.parquet' for name in bronze.TABLES}
    sources['transactions'] = 'core-banking-export/transactions'
    for name, source in sources.items():
        frame = (spark.read.parquet(f'/source/{source}')
                 .withColumn('_source', F.col('_metadata.file_path'))
                 .withColumn('_ingested_at', F.current_timestamp()))
        bronze.save(frame.coalesce(2), 'raw_' + name, 'overwrite', root=bronze.BRONZE)
    raw = spark.table('bronze.raw_transactions')
    rows, unique, days, invalid = raw.selectExpr(
        'count(*)', 'count(distinct transaction_id)', 'count(distinct export_date)',
        "count_if(card_id is null or card_id not rlike '^card_[0-9a-f]{8}$' or transaction_id is null "
        "or merchant_id is null or txn_ts is null or created_ts is null or amount_vnd is null)"
    ).first()
    if invalid or not rows > unique > 0 or days != 288:
        raise ValueError(f'Export quality failed: {rows=} {unique=} {days=} {invalid=}')
    print(f'Bronze: {rows} export rows, {unique} unique IDs, {days} export dates')
    return sources, unique


def clean(spark, unique):
    units = silver.unit_lookup(spark).cache()
    if units.select('unit').distinct().count() != 34:
        raise ValueError('Incorrect province mapping')
    silver.build_transactions(spark, units)
    silver.build_customers(spark, units)
    units.unpersist()
    rows, ids, invalid = spark.table('silver.stg_transactions').selectExpr(
        'count(*)', 'count(distinct transaction_id)',
        "count_if(not coalesce(amount_vnd > 0 and channel in ('pos','ecom','atm') "
        "and currency in ('VND','USD') and status in ('settled','reversed') "
        "and auth_method is not null and txn_date is not null and txn_unit is not null, false))"
    ).first()
    if rows != unique or ids != unique or invalid:
        raise ValueError('Silver transaction reconciliation failed')


def build_star(spark, unique):
    for name, builder in [('dim_customer', gold.dim_customer), ('dim_card', gold.dim_card),
                          ('dim_merchant', gold.dim_merchant), ('dim_date', gold.dim_date),
                          ('fact_transaction', gold.fact_transaction)]:
        gold.save(builder(spark), name, 'txn_month' if name == 'fact_transaction' else None)
    checks = gold.checks(spark)
    print(f'Gold: {checks} upstream star-schema checks passed')
    labels.build(spark, date(2026, 10, 15))
    spark.conf.unset('spark.databricks.delta.commitInfo.userMetadata')
    rows, ids, positives, invalid = spark.table(labels.TABLE).selectExpr(
        'count(*)', 'count(distinct transaction_id)', 'count_if(is_fraud)',
        'count_if(customer_id is null or is_fraud is null or date(fraud_reported_ts) > label_as_of)'
    ).first()
    if rows != unique or ids != rows or not 0 < positives < rows or invalid:
        raise ValueError('Label reconciliation failed')
    features.build(spark)
    features.check(spark)
    return checks, positives


def run(spark):
    for zone in ('bronze', 'silver', 'gold'):
        spark.sql(f"CREATE DATABASE {zone} LOCATION '{SNAPSHOT}/{zone}'")
    sources, unique = load_sources(spark)
    clean(spark, unique)
    checks, positives = build_star(spark, unique)
    # Reopen each Delta path independently of the session's catalog.
    tables = {}
    for log in sorted(SNAPSHOT.glob('*/*/_delta_log')):
        table = log.parent
        tables[f'{table.parent.name}.{table.name}'] = spark.read.format('delta').load(str(table)).count()
    if len(tables) != len(sources) + 2 + 7 or tables[features.TABLE] < features.SAMPLE:
        raise ValueError('Missing medallion outputs')
    report = dict(runId=RUN_ID, sources=list(sources.values()), tables=tables, spark=spark.version,
                  labelAsOf='2026-10-15', positives=positives, goldChecks=checks, sampleChecks=features.SAMPLE)
    (SNAPSHOT / 'report.json').write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    spark = (SparkSession.builder.master('local[2]').appName('velura_medallion')
             .config('spark.driver.memory', '768m')
             .config('spark.driver.extraJavaOptions', '-XX:ActiveProcessorCount=2 -XX:TieredStopAtLevel=1 -XX:+UseSerialGC')
             .config('spark.driver.host', '127.0.0.1')
             .config('spark.ui.enabled', 'false')
             .config('spark.ui.showConsoleProgress', 'false')
             .config('spark.sql.session.timeZone', 'Asia/Ho_Chi_Minh')
             .config('spark.sql.warehouse.dir', '/tmp/warehouse')
             .config('spark.sql.shuffle.partitions', '4')
             .config('spark.sql.files.maxPartitionNum', '8')
             .config('spark.databricks.delta.snapshotPartitions', '2')
             .config('spark.sql.extensions', 'io.delta.sql.DeltaSparkSessionExtension')
             .config('spark.sql.catalog.spark_catalog', 'org.apache.spark.sql.delta.catalog.DeltaCatalog')
             .getOrCreate())
    spark.sparkContext.setLogLevel('ERROR')
    try:
        run(spark)
    finally:
        spark.stop()
