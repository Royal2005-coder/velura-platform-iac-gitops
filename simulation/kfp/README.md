# Banking fraud ML pipeline on Velura KFP (`velura_bank_fraud_train`)

The 7-step MLOps pipeline for the banking project, running natively on the Velura
data platform (Kubeflow Pipelines 2.5 standalone in namespace `kubeflow`,
MLflow `http://mlflow:5000` in `data-platform`, MinIO `s3://lakehouse` in `kubeflow`,
feature store in `velura-sim`).

| Step | Component | What it does |
|---|---|---|
| 1 | `load-labels` | mature labels (`event_timestamp < label_as_of - 60d`) from `s3://lakehouse/gold/label_transaction`, starts the MLflow run |
| 2 | `get-training-data` | point-in-time feature set `velura_bank_fraud_v1` (20 features) from gold + readiness check of Redis online store and Postgres feature DB |
| 3 | `validate-data` | 9 data quality gates (feature contract, row/fraud minimums, maturity, null limits, finiteness...) - failure stops the run |
| 4 | `time-split` | train / valid / test windows with 60-day label-maturity gaps |
| 5 | `train` | XGBoost on the 20 features, thresholds `t_low`/`t_high` from validation, model card + thresholds in MLflow and S3 |
| 6 | `evaluate` | test metrics (PR-AUC, ROC-AUC, recall@1%FPR, decline/step-up rates) against the `production` model; promotion gate |
| 7 | `register` | MLflow Model Registry `velura_bank_fraud_model`: new version, alias `challenger` when passed, `production` on the first passing run |

All steps run the same signed image `ghcr.io/royal2005-coder/banking-ml-train:<version>`
(`install_kfp_package=False`, no pip at run time) and read credentials from the
in-cluster secrets `s3-credentials` and `feast-credentials` (mounted as env by the
pipeline spec; no secret in git or in the compiled YAML).

## Prerequisites (once per cluster)

```bash
scripts/kubeflow_ml_bootstrap.sh            # secrets, ghcr-pull on SA pipeline-runner, velura-sim ingress
simulation/kfp/submit.sh --build            # build + push + cosign-sign image, compile, upload, run
```

`kubeflow_ml_bootstrap.sh` creates in namespace `kubeflow`:
- `s3-credentials` (`access_key`, `secret_key`) copied from `mlpipeline-minio-artifact`;
- `feast-credentials` (`ml_db_password`, `redis_password`) copied from `velura-sim/replay-db`;
- `ghcr-pull` + `imagePullSecrets` on ServiceAccount `pipeline-runner`;
- NetworkPolicy `velura-sim/kubeflow-ml-ingress` allowing `kubeflow` pods to reach
  `pg:5432` and `redis:6379`.

## Gold data for the pipeline

The batch medallion job writes gold parquet to `/tables/current/gold` inside the
`batch-medallion` pod. The pipeline reads the same tables from `s3://lakehouse/gold`
(MinIO), uploaded once after a batch run:

```bash
simulation/kfp/export_gold.sh               # -> /tmp/lh/gold
# upload with the built image (banking_ml is at /opt/ml inside the image; mount the script)
docker run --rm --network host \
  -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e S3_ENDPOINT=http://minio-service.kubeflow.svc.cluster.local:9000 \
  -v /tmp/lh/gold:/gold:ro -v "$PWD/simulation/kfp:/app:ro" -w /app \
  ghcr.io/royal2005-coder/banking-ml-train:1.0.0 python upload_gold.py /gold
```

`upload_gold.py` creates bucket `lakehouse` when missing and writes
`gold/<table>/**.parquet` (it skips `_delta_log`).

## Run and verify

```bash
simulation/kfp/submit.sh --no-run           # compile + upload version 1.0.0
simulation/kfp/submit.sh                    # compile + upload + submit run (label_as_of 2026-10-15)
kubectl -n kubeflow get workflows | grep velura-bank-fraud
```

Result of the reference run (2026-12-20, `label_as_of=2026-10-15`, image 1.0.0):
7/7 steps Succeeded, training set 93,182 rows / 308 frauds, test PR-AUC 0.0111,
ROC-AUC 0.589, recall@1%FPR 0.0455; model v1 = `production`, v2 = `challenger`.
The simulated corpus labels are noisy (base rate 0.33%, PR-AUC ~3.4x lift); a richer
46-feature experiment on the same gold tables gave the same ~0.01 PR-AUC, so the
20-feature contract is kept.

## Files

| File | Purpose |
|---|---|
| `pipeline_bank_fraud.py` | pipeline DSL + 7 components + `--compile/--upload/--run` CLI |
| `banking_ml/` | shared library in the image (`s3io`, `features` contract, `evaluate` rules) |
| `Dockerfile` | runtime image (python 3.12-slim + pandas/pyarrow/boto3/xgboost/mlflow-skinny/kfp/redis/psycopg2) |
| `upload_gold.py` | uploads `/gold` parquet tree to `s3://lakehouse/gold` |
| `export_gold.sh` | pulls the gold layer out of the `batch-medallion` pod |
| `submit.sh` | build/sign image (optional), compile, upload, run |
