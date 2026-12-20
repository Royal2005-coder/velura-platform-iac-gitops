"""Velura banking KFP pipeline `velura_bank_fraud_train`: the 7 MLOps steps on the Velura data platform.

Same step contract as upstream `train_fraud_model` (load_labels -> get_training_data -> validate_data ->
time_split -> train -> evaluate -> register) but running natively on the Velura lakehouse:

  * every step runs the signed private image ghcr.io/royal2005-coder/banking-ml-train (banking_ml library);
  * data is the gold layer exported by the batch medallion job to s3://lakehouse/gold (MinIO in kubeflow);
  * credentials come from the in-cluster secrets `s3-credentials` (access_key, secret_key) and
    `feast-credentials` (ml_db_password, redis_password) mounted as env by kfp.kubernetes;
  * artifacts and metrics go to MLflow (http://mlflow:5000, Model Registry `velura_bank_fraud_model`);
  * steps exchange S3 paths and the MLflow run id, never data: everything lands in
    s3://lakehouse/ml/runs/<run id>/.

Usage (host venv with kfp):
  python simulation/kfp/pipeline_bank_fraud.py --compile
  ML_IMAGE=ghcr.io/royal2005-coder/banking-ml-train:1.0.0 python simulation/kfp/pipeline_bank_fraud.py --upload 1.0.0
  python simulation/kfp/pipeline_bank_fraud.py --run --label-as-of 2026-10-15
"""
import argparse
import json
import os
from typing import NamedTuple

from kfp import compiler, dsl, kubernetes

IMAGE = os.environ.get("ML_IMAGE", "ghcr.io/royal2005-coder/banking-ml-train:1.0.0")
KFP_HOST = os.environ.get("KFP_HOST", "http://127.0.0.1:31888")
S3_ENDPOINT = os.environ.get("S3_ENDPOINT", "http://minio-service.kubeflow.svc.cluster.local:9000")
PIPELINE = "velura_bank_fraud_train"
REGISTERED_MODEL = "velura_bank_fraud_model"


def component(f):
    """Lightweight component on the signed private image (kfp preinstalled: no pip at run time)."""
    return dsl.component(base_image=IMAGE, install_kfp_package=False)(f)


@component
def load_labels(label_as_of: str, negative_rate: float, feature_service: str, kfp_run_id: str) -> str:
    """Step 1: mature labels as of label_as_of; starts the MLflow run (tagged with the KFP run and image)."""
    import os

    import mlflow
    import pandas as pd
    from mlflow.tracking import MlflowClient

    from banking_ml import features, s3io

    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    client = MlflowClient()
    experiment = "velura_banking_fraud"
    exp = client.get_experiment_by_name(experiment)
    exp_id = exp.experiment_id if exp is not None else client.create_experiment(experiment)
    run = client.create_run(
        exp_id,
        tags={
            "pipeline": "velura_bank_fraud_train",
            "kfp_run_id": kfp_run_id,
            "ml_image": os.environ.get("ML_IMAGE", ""),
            "feature_service": feature_service,
        },
    )
    run_id = run.info.run_id
    for k, v in {"label_as_of": label_as_of, "negative_rate": negative_rate, "feature_service": feature_service}.items():
        client.log_param(run_id, k, str(v))

    labels = s3io.read_parquet(f"{s3io.GOLD_PREFIX}/label_transaction")
    labels["event_timestamp"] = pd.to_datetime(labels["event_timestamp"])
    cutoff = features.mature_cutoff(label_as_of)
    mature = labels[labels["event_timestamp"] < cutoff].copy()
    if mature.empty:
        raise ValueError(f"no mature labels before {cutoff}")
    path = s3io.write_parquet(mature, f"ml/runs/{run_id}/labels.parquet")
    client.log_metric(run_id, "labels.rows", float(len(mature)))
    client.log_metric(run_id, "labels.frauds", float(int(mature["is_fraud"].sum())))
    client.log_metric(run_id, "labels.cards", float(mature["card_id"].nunique()))
    client.log_metric(run_id, "labels.immature_dropped", float(len(labels) - len(mature)))
    client.set_tag(run_id, "labels.path", path)
    return run_id


@component
def get_training_data(run_id: str, label_as_of: str, feature_service: str) -> int:
    """Step 2: point-in-time gold features -> versioned training set; checks feature store readiness."""
    import io
    import os

    import mlflow
    import pandas as pd
    import psycopg2
    import redis
    from mlflow.tracking import MlflowClient

    from banking_ml import features, s3io

    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    client = MlflowClient()

    labels = pd.read_parquet(io.BytesIO(s3io.read_key(f"ml/runs/{run_id}/labels.parquet")))
    stats = s3io.read_parquet(f"{s3io.GOLD_PREFIX}/feat_card_txn_stats_daily")
    fact = s3io.read_parquet(f"{s3io.GOLD_PREFIX}/fact_transaction")
    cards = s3io.read_parquet(f"{s3io.GOLD_PREFIX}/dim_card")
    merchants = s3io.read_parquet(f"{s3io.GOLD_PREFIX}/dim_merchant")

    frame, report = features.build(labels, stats, fact, cards, merchants, label_as_of)
    if frame.empty:
        raise ValueError("training set is empty")
    path = s3io.write_parquet(frame, f"ml/runs/{run_id}/training_set.parquet")

    # Feature store readiness with the in-cluster feast-credentials secret:
    # online store = Redis (velura-sim/redis), feature DB = Postgres (velura-sim/pg, replay schema).
    online = redis.Redis(
        host=os.environ["REDIS_HOST"],
        port=int(os.environ.get("REDIS_PORT", "6379")),
        password=os.environ["REDIS_PASSWORD"],
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    online_keys = int(online.dbsize())
    online.close()
    conn = psycopg2.connect(
        host=os.environ["ML_DB_HOST"],
        port=int(os.environ.get("ML_DB_PORT", "5432")),
        dbname=os.environ["ML_DB_NAME"],
        user=os.environ["ML_DB_USER"],
        password=os.environ["ML_DB_PASSWORD"],
        connect_timeout=5,
    )
    with conn.cursor() as cur:
        cur.execute("select count(*) from runs")
        db_runs = int(cur.fetchone()[0])
    conn.close()

    version = int(str(label_as_of).replace("-", ""))
    client.log_param(run_id, "training_set.path", path)
    client.log_param(run_id, "training_set.version", str(version))
    for k, v in {
        "training_set.rows": report["rows"],
        "training_set.frauds": report["frauds"],
        "training_set.cards": report["cards"],
        "training_set.immature_dropped": report["immature_dropped"],
        "training_set.labels_without_fact": report["labels_without_fact"],
        "feature_store.online_keys": online_keys,
        "feature_store.db_runs": db_runs,
    }.items():
        client.log_metric(run_id, k, float(v))
    return version


@component
def validate_data(run_id: str, version: int, feature_service: str):
    """Step 3: data quality gates; raises (and stops the run) on any failure."""
    import io
    import os

    import mlflow
    import numpy as np
    import pandas as pd
    from mlflow.tracking import MlflowClient

    from banking_ml import features, s3io

    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    client = MlflowClient()
    df = pd.read_parquet(io.BytesIO(s3io.read_key(f"ml/runs/{run_id}/training_set.parquet")))
    ts = pd.to_datetime(df["event_timestamp"])
    cutoff = features.mature_cutoff(df["label_as_of"].iloc[0])
    frauds = int(df["is_fraud"].sum())

    null_ok = True
    for name in features.FEATURES:
        share = float(df[name].isna().mean())
        limit = 0.3 if name in features.HISTORY_FEATURES else 0.0
        if share > limit:
            null_ok = False
    finite_ok = bool(np.isfinite(df[features.FEATURES].to_numpy(dtype="float64")[~df[features.FEATURES].isna().to_numpy()]).all())

    checks = {
        "feature_contract_20": len(features.FEATURES) == 20 and len(set(features.FEATURES)) == 20
        and all(f in df.columns for f in features.FEATURES),
        "rows_min_1000": len(df) >= 1000,
        "frauds_min_30": frauds >= 30 and frauds < len(df),
        "unique_transactions": not bool(df["transaction_id"].duplicated().any()),
        "labels_mature": bool(ts.max() < cutoff),
        "nulls_within_limits": null_ok,
        "features_finite": finite_ok,
        "amount_positive": bool((df["amount"] > 0).all()),
        "card_issue_nonneg": bool((df["days_since_card_issue"] >= 0).all()),
    }
    for name, ok in checks.items():
        client.log_metric(run_id, f"gate.{name}", 1.0 if ok else 0.0)
    failed = [name for name, ok in checks.items() if not ok]
    client.set_tag(run_id, "validation.passed", "true" if not failed else "false")
    if failed:
        raise ValueError(f"data validation failed: {failed}")
    client.log_metric(run_id, "validation.rows", float(len(df)))
    client.log_metric(run_id, "validation.frauds", float(frauds))


@component
def time_split(run_id: str, version: int, label_as_of: str, feature_service: str) -> NamedTuple("Splits", train=str, val=str, test=str):
    """Step 4: train / valid / test parquet with 60-day label-maturity gaps checked."""
    import io
    import os

    import mlflow
    import pandas as pd
    from mlflow.tracking import MlflowClient

    from banking_ml import features, s3io

    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    client = MlflowClient()
    df = pd.read_parquet(io.BytesIO(s3io.read_key(f"ml/runs/{run_id}/training_set.parquet")))
    as_of = pd.Timestamp(label_as_of)
    mature_end = features.mature_cutoff(as_of)
    test_start = mature_end - pd.Timedelta(days=37)
    valid_start = test_start - pd.Timedelta(days=30)
    train_end = valid_start - pd.Timedelta(days=features.MATURITY_DAYS)
    start = pd.Timestamp(os.environ.get("TRAIN_START", "2026-01-01"))

    if not (start < train_end and train_end + pd.Timedelta(days=features.MATURITY_DAYS) <= valid_start and valid_start < test_start <= mature_end and test_start + pd.Timedelta(days=features.MATURITY_DAYS) <= as_of):
        raise ValueError(f"split windows are not ordered / mature: train_end={train_end} valid={valid_start} test={test_start}..{mature_end}")
    windows = {"train": (start, train_end), "valid": (valid_start, test_start), "test": (test_start, mature_end)}
    ts = pd.to_datetime(df["event_timestamp"])
    paths = {}
    for name, (lo, hi) in windows.items():
        part = df[(ts >= lo) & (ts < hi)].copy()
        if part.empty or part["is_fraud"].nunique() < 2:
            raise ValueError(f"split {name} is empty or single-class: {len(part)} rows")
        paths[name] = s3io.write_parquet(part, f"ml/runs/{run_id}/{name}.parquet")
        client.log_metric(run_id, f"split.{name}.rows", float(len(part)))
        client.log_metric(run_id, f"split.{name}.frauds", float(int(part["is_fraud"].sum())))
        client.log_param(run_id, f"window.{name}", f"{lo.date()}..{hi.date()}")
    return paths["train"], paths["valid"], paths["test"]


@component
def train(run_id: str, train_path: str, val_path: str, feature_service: str, num_workers: int, executors: int,
          max_depth: int, learning_rate: float, n_estimators: int) -> str:
    """Step 5: XGBoost on the point-in-time features; thresholds from validation; model artifact in MLflow."""
    import io
    import json
    import os
    import shutil
    import tempfile

    import mlflow
    import pandas as pd
    import xgboost as xgb
    from mlflow.tracking import MlflowClient

    from banking_ml import evaluate as ev
    from banking_ml import features, s3io

    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    client = MlflowClient()

    def _key(uri):
        parts = uri.split("/", 3)
        return parts[3] if len(parts) == 4 else uri

    train_df = pd.read_parquet(io.BytesIO(s3io.read_key(_key(train_path))))
    val_df = pd.read_parquet(io.BytesIO(s3io.read_key(_key(val_path))))

    x_train = train_df[features.FEATURES].to_numpy(dtype="float32")
    y_train = train_df["is_fraud"].to_numpy(dtype=int)
    x_val = val_df[features.FEATURES].to_numpy(dtype="float32")
    y_val = val_df["is_fraud"].to_numpy(dtype=int)
    params = {
        "objective": "binary:logistic",
        "tree_method": "hist",
        "device": "cpu",
        "nthread": 2,
        "seed": 42,
        "max_depth": int(max_depth),
        "eta": float(learning_rate),
        "min_child_weight": 5,
    }
    booster = xgb.train(params, xgb.DMatrix(x_train, label=y_train, nthread=2), num_boost_round=int(n_estimators))
    thresholds = ev.ModelEvaluator.thresholds(y_val, booster.inplace_predict(x_val))
    booster.set_attr(t_low=str(thresholds["t_low"]), t_high=str(thresholds["t_high"]))
    raw = bytes(booster.save_raw(raw_format="ubj"))

    run_key = f"ml/runs/{run_id}"
    s3io.write_bytes(raw, f"{run_key}/model/model.ubj")
    card = {
        "model": "velura_bank_fraud_model",
        "feature_service": feature_service,
        "features": features.FEATURES,
        "params": params,
        "rounds": int(n_estimators),
        "thresholds": thresholds,
        "train_rows": int(len(train_df)),
        "train_frauds": int(y_train.sum()),
        "valid_rows": int(len(val_df)),
        "valid_frauds": int(y_val.sum()),
        "label_as_of": str(train_df["label_as_of"].iloc[0]),
        "ml_image": os.environ.get("ML_IMAGE", ""),
        "xgboost": xgb.__version__,
    }
    s3io.write_bytes(json.dumps(card, indent=2).encode(), f"{run_key}/model/model_card.json")
    s3io.write_bytes(json.dumps(thresholds, indent=2).encode(), f"{run_key}/model/thresholds.json")

    tmp = tempfile.mkdtemp()
    try:
        with open(os.path.join(tmp, "model.ubj"), "wb") as f:
            f.write(raw)
        with open(os.path.join(tmp, "model_card.json"), "w", encoding="utf-8") as f:
            json.dump(card, f, indent=2)
        with open(os.path.join(tmp, "thresholds.json"), "w", encoding="utf-8") as f:
            json.dump(thresholds, f, indent=2)
        client.log_artifact(run_id, tmp, artifact_path="model")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    for k, v in {"max_depth": max_depth, "learning_rate": learning_rate, "n_estimators": n_estimators,
                 "num_workers": num_workers, "executors": executors}.items():
        client.log_param(run_id, k, str(v))
    for k, v in {"train.rows": len(train_df), "train.frauds": int(y_train.sum()),
                 "valid.rows": len(val_df), "valid.frauds": int(y_val.sum()),
                 "t_low": thresholds["t_low"], "t_high": thresholds["t_high"]}.items():
        client.log_metric(run_id, k, float(v))
    return f"s3://{s3io.BUCKET}/{run_key}/model"


@component
def evaluate(run_id: str, model_dir: str, val_path: str, test_path: str, feature_service: str,
             min_pr_auc_gain: float, metrics: dsl.Output[dsl.Metrics]) -> bool:
    """Step 6: thresholds on validation, test metrics vs the production model; returns `passed`."""
    import io
    import json
    import os
    import shutil
    import tempfile

    import mlflow
    import pandas as pd
    import xgboost as xgb
    from mlflow.tracking import MlflowClient

    from banking_ml import evaluate as ev
    from banking_ml import features, s3io

    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    client = MlflowClient()

    def _key(uri):
        parts = uri.split("/", 3)
        return parts[3] if len(parts) == 4 else uri

    model_key = _key(model_dir)
    booster = xgb.Booster()
    booster.load_model(bytearray(s3io.read_key(f"{model_key}/model.ubj")))
    val_df = pd.read_parquet(io.BytesIO(s3io.read_key(_key(val_path))))
    test_df = pd.read_parquet(io.BytesIO(s3io.read_key(_key(test_path))))

    x_val = val_df[features.FEATURES].to_numpy(dtype="float32")
    y_val = val_df["is_fraud"].to_numpy(dtype=int)
    x_test = test_df[features.FEATURES].to_numpy(dtype="float32")
    y_test = test_df["is_fraud"].to_numpy(dtype=int)
    evaluator = ev.ModelEvaluator(min_pr_auc_gain=float(min_pr_auc_gain))
    thresholds = evaluator.thresholds(y_val, booster.inplace_predict(x_val))
    candidate = evaluator.metrics(y_test, booster.inplace_predict(x_test), thresholds)

    production = None
    production_version = None
    try:
        mv = client.get_model_version_by_alias("velura_bank_fraud_model", "production")
        production_version = int(mv.version)
        tmp = tempfile.mkdtemp()
        try:
            path = client.download_artifacts(mv.run_id, "model/model.ubj", tmp)
            prod_booster = xgb.Booster()
            prod_booster.load_model(path)
            prod_thresholds = thresholds
            try:
                with open(client.download_artifacts(mv.run_id, "model/thresholds.json", tmp), encoding="utf-8") as f:
                    prod_thresholds = json.load(f)
            except Exception:
                pass
            production = evaluator.metrics(y_test, prod_booster.inplace_predict(x_test), prod_thresholds)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        production = None

    passed = bool(evaluator.passed(candidate, production))
    evaluation = {
        "candidate": candidate,
        "production": production,
        "production_version": production_version,
        "thresholds": thresholds,
        "min_pr_auc_gain": float(min_pr_auc_gain),
        "passed": passed,
        "feature_service": feature_service,
        "features": features.FEATURES,
    }
    s3io.write_bytes(json.dumps(evaluation, indent=2).encode(), f"ml/runs/{run_id}/evaluation.json")
    tmp = tempfile.mkdtemp()
    try:
        with open(os.path.join(tmp, "evaluation.json"), "w", encoding="utf-8") as f:
            json.dump(evaluation, f, indent=2)
        client.log_artifact(run_id, tmp, artifact_path="evaluation")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    for k in ("pr_auc", "roc_auc", "recall_at_1pct_fpr", "precision_at_t_high", "decline_rate", "step_up_rate"):
        metrics.log_metric(k, round(candidate[k], 5))
        if production is not None:
            metrics.log_metric(f"production_{k}", round(production[k], 5))
        client.log_metric(run_id, f"test.{k}", float(candidate[k]))
    metrics.log_metric("passed", int(passed))
    client.log_metric(run_id, "promotion.passed", 1.0 if passed else 0.0)
    if production is not None:
        for k, v in production.items():
            client.log_metric(run_id, f"production.{k}", float(v))
    client.set_tag(run_id, "evaluation.passed", "true" if passed else "false")
    return passed


@component
def register(run_id: str, model_dir: str, test_path: str, passed: bool, label_as_of: str,
             feature_service: str) -> int:
    """Step 7: MLflow model version; alias challenger when passed, production on the first passing run."""
    import os

    import mlflow
    from mlflow.tracking import MlflowClient

    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    client = MlflowClient()
    name = "velura_bank_fraud_model"
    try:
        client.get_registered_model(name)
    except Exception:
        client.create_registered_model(name, description="Velura bank card fraud model (gold lakehouse, 20 features)")
    mv = client.create_model_version(name=name, source=f"runs:/{run_id}/model", run_id=run_id)
    version = int(mv.version)
    tags = {
        "feature_service": feature_service,
        "label_as_of": label_as_of,
        "ml_image": os.environ.get("ML_IMAGE", ""),
        "passed": str(bool(passed)).lower(),
    }
    for k, v in tags.items():
        client.set_model_version_tag(name, str(version), k, v)

    if passed:
        client.set_registered_model_alias(name, "challenger", str(version))
    production = None
    try:
        production = client.get_model_version_by_alias(name, "production")
    except Exception:
        production = None
    if passed and production is None:
        client.set_registered_model_alias(name, "production", str(version))
        client.set_model_version_tag(name, str(version), "stage", "production")
    else:
        client.set_model_version_tag(name, str(version), "stage", "challenger" if passed else "candidate")

    client.log_metric(run_id, "registry.version", float(version))
    client.set_tag(run_id, "registry.model", name)
    client.set_tag(run_id, "registry.alias", "production" if passed and production is None else ("challenger" if passed else "none"))
    client.set_terminated(run_id, "FINISHED")
    return version


def env(task, memory: str = "3Gi", cpu: str = "1"):
    """In-cluster secrets as env (never in the pipeline spec), endpoints, resource limits, no caching."""
    kubernetes.use_secret_as_env(task, "s3-credentials", {"access_key": "AWS_ACCESS_KEY_ID", "secret_key": "AWS_SECRET_ACCESS_KEY"})
    kubernetes.use_secret_as_env(task, "feast-credentials", {"ml_db_password": "ML_DB_PASSWORD", "redis_password": "REDIS_PASSWORD"})
    kubernetes.use_field_path_as_env(task, "POD_IP", "status.podIP")
    kubernetes.use_field_path_as_env(task, "POD_NAMESPACE", "metadata.namespace")
    # Workflow pods run as non-root uid 10001 under Pod Security restricted.
    task.set_env_variable("HOME", "/tmp")
    task.set_env_variable("TMPDIR", "/tmp")
    task.set_env_variable("MLFLOW_TRACKING_URI", "http://mlflow:5000")
    task.set_env_variable("ML_IMAGE", IMAGE)
    task.set_env_variable("S3_ENDPOINT", S3_ENDPOINT)
    task.set_env_variable("S3_BUCKET", "lakehouse")
    task.set_env_variable("ML_DB_HOST", "pg.velura-sim.svc.cluster.local")
    task.set_env_variable("ML_DB_NAME", "simulation")
    task.set_env_variable("ML_DB_USER", "replay")
    task.set_env_variable("REDIS_HOST", "redis.velura-sim.svc.cluster.local")
    task.set_memory_request("1Gi").set_memory_limit(memory).set_cpu_limit(cpu).set_caching_options(False)
    return task


@dsl.pipeline(name="velura_bank_fraud_train", description="Velura bank fraud model: gold lakehouse -> point-in-time features -> XGBoost -> MLflow")
def velura_bank_fraud_train(label_as_of: str = "2026-10-15", negative_rate: float = 0.02,
                            feature_service: str = "velura_bank_fraud_v1", num_workers: int = 2,
                            executors: int = 2, max_depth: int = 4, learning_rate: float = 0.08,
                            n_estimators: int = 200, min_pr_auc_gain: float = 0.005):
    """The 7 steps: register always runs; a model that did not pass is kept as a version without an alias."""
    s1 = env(load_labels(label_as_of=label_as_of, negative_rate=negative_rate, feature_service=feature_service,
                         kfp_run_id=dsl.PIPELINE_JOB_ID_PLACEHOLDER), "2Gi", "1")
    s2 = env(get_training_data(run_id=s1.output, label_as_of=label_as_of, feature_service=feature_service), "4Gi", "2")
    s3 = env(validate_data(run_id=s1.output, version=s2.output, feature_service=feature_service), "2Gi", "1")
    s4 = env(time_split(run_id=s1.output, version=s2.output, label_as_of=label_as_of,
                        feature_service=feature_service).after(s3), "2Gi", "1")
    s5 = env(train(run_id=s1.output, train_path=s4.outputs["train"], val_path=s4.outputs["val"],
                   feature_service=feature_service, num_workers=num_workers, executors=executors,
                   max_depth=max_depth, learning_rate=learning_rate, n_estimators=n_estimators), "3Gi", "2")
    s6 = env(evaluate(run_id=s1.output, model_dir=s5.output, val_path=s4.outputs["val"],
                      test_path=s4.outputs["test"], feature_service=feature_service,
                      min_pr_auc_gain=min_pr_auc_gain), "2Gi", "1")
    env(register(run_id=s1.output, model_dir=s5.output, test_path=s4.outputs["test"], passed=s6.outputs["Output"],
                 label_as_of=label_as_of, feature_service=feature_service), "2Gi", "1")


def images(package: str) -> set:
    """Every container image a compiled package runs."""
    with open(package, encoding="utf-8") as f:
        return {line.split("image:", 1)[1].strip() for line in f if line.strip().startswith("image:")}


def upload(package: str, version: str) -> dict:
    """The package as version `version` of the KFP pipeline (reused when it already exists)."""
    import kfp

    client = kfp.Client(host=KFP_HOST)
    pipeline_id = client.get_pipeline_id(PIPELINE) or client.upload_pipeline(package, PIPELINE).pipeline_id
    versions = client.list_pipeline_versions(pipeline_id, page_size=200).pipeline_versions
    found = [v for v in versions or [] if v.display_name == version]
    if found:
        client.delete_pipeline_version(pipeline_id, found[0].pipeline_version_id)
    v = client.upload_pipeline_version(package, version, pipeline_id=pipeline_id)
    return {"pipeline_id": pipeline_id, "version_id": v.pipeline_version_id, "version": version, "image": IMAGE}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--compile", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--upload", metavar="VERSION", help="upload as this pipeline version (the tag of ML_IMAGE)")
    ap.add_argument("--label-as-of", default="2026-10-15")
    a = ap.parse_args()
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "velura_bank_fraud_train.yaml")
    compiler.Compiler().compile(velura_bank_fraud_train, out)
    assert images(out) == {IMAGE}, f"steps run {images(out)}, expected only {IMAGE}"
    print(f"compiled {out}, every step on {IMAGE}")
    if a.upload:
        assert IMAGE.endswith(f":{a.upload}"), f"ML_IMAGE {IMAGE} is not the image of version {a.upload}"
        print(json.dumps(upload(out, a.upload)))
    if a.run:
        import kfp

        run = kfp.Client(host=KFP_HOST).create_run_from_pipeline_package(
            out, arguments={"label_as_of": a.label_as_of}, experiment_name="velura_banking_fraud", enable_caching=False)
        print(f"run {run.run_id}")
