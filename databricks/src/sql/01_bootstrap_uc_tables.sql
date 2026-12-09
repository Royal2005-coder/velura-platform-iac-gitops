-- VELURA Unity Catalog DDL Bootstrap (run via Lakeflow SQL task)
CREATE SCHEMA IF NOT EXISTS IDENTIFIER(:catalog || '.bronze');
CREATE SCHEMA IF NOT EXISTS IDENTIFIER(:catalog || '.silver');
CREATE SCHEMA IF NOT EXISTS IDENTIFIER(:catalog || '.gold');
CREATE SCHEMA IF NOT EXISTS IDENTIFIER(:catalog || '.ml');
CREATE SCHEMA IF NOT EXISTS IDENTIFIER(:catalog || '.governance');

CREATE TABLE IF NOT EXISTS IDENTIFIER(:catalog || '.governance.decision_journal') (
  auth_id STRING NOT NULL,
  stan STRING NOT NULL,
  rrn STRING NOT NULL,
  card_id STRING NOT NULL,
  decision STRING NOT NULL,
  score DOUBLE,
  model_version STRING,
  model_version_digest STRING,
  git_commit STRING,
  feature_schema_hash STRING NOT NULL,
  feature_snapshot_json STRING NOT NULL,
  fallback BOOLEAN NOT NULL,
  fallback_cause STRING,
  fineract_posting_id STRING,
  latency_ms DOUBLE,
  created_at_utc TIMESTAMP NOT NULL
) USING DELTA;

CREATE TABLE IF NOT EXISTS IDENTIFIER(:catalog || '.gold.delayed_labels') (
  auth_id STRING NOT NULL,
  transaction_id STRING,
  is_fraud INT NOT NULL,
  label_source STRING NOT NULL,
  dispute_reported_at_utc TIMESTAMP,
  mature_at_utc TIMESTAMP,
  label_as_of DATE NOT NULL
) USING DELTA;

CREATE TABLE IF NOT EXISTS IDENTIFIER(:catalog || '.gold.fact_transaction') (
  auth_id STRING NOT NULL,
  stan STRING NOT NULL,
  rrn STRING NOT NULL,
  card_id STRING NOT NULL,
  amount_vnd BIGINT NOT NULL,
  currency STRING NOT NULL,
  channel STRING NOT NULL,
  decision STRING NOT NULL,
  is_fraud INT,
  fineract_posting_id STRING,
  settled_at_utc TIMESTAMP
) USING DELTA;

CREATE TABLE IF NOT EXISTS IDENTIFIER(:catalog || '.ml.model_health_daily') (
  metric_date DATE NOT NULL,
  model_id STRING NOT NULL,
  channel STRING NOT NULL,
  txn_count BIGINT NOT NULL,
  fraud_count BIGINT NOT NULL,
  fraud_loss_prevented_vnd DOUBLE NOT NULL,
  pr_auc DOUBLE NOT NULL,
  recall_at_1pct_fpr DOUBLE NOT NULL,
  ece DOUBLE NOT NULL,
  brier_score DOUBLE NOT NULL,
  max_feature_psi DOUBLE NOT NULL,
  p95_latency_ms DOUBLE NOT NULL,
  fallback_rate DOUBLE NOT NULL,
  dlq_rate DOUBLE NOT NULL,
  subgroup_max_recall_gap DOUBLE NOT NULL
) USING DELTA;

CREATE TABLE IF NOT EXISTS IDENTIFIER(:catalog || '.ml.model_degradation_events') (
  detected_at_utc TIMESTAMP NOT NULL,
  model_id STRING NOT NULL,
  degradation_group STRING NOT NULL,
  severity STRING NOT NULL,
  metric_name STRING NOT NULL,
  metric_value DOUBLE NOT NULL,
  threshold_value DOUBLE NOT NULL,
  recommended_action STRING NOT NULL
) USING DELTA;

CREATE TABLE IF NOT EXISTS IDENTIFIER(:catalog || '.governance.mrm_evidence_registry') (
  model_id STRING NOT NULL,
  model_version STRING NOT NULL,
  gate_verdict STRING NOT NULL,
  s3_evidence_prefix STRING NOT NULL,
  checksums_sha256_uri STRING NOT NULL,
  approved_by STRING,
  created_at_utc TIMESTAMP NOT NULL
) USING DELTA;
