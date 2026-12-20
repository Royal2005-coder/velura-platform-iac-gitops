"""Hourly BankOps dashboard freshness check.

Source of truth for Airflow DAGs: the Airflow deployment in
k8s/data-platform/02-airflow.yaml runs a git-sync sidecar that clones this
repository (ref main, period 60s) and points AIRFLOW__CORE__DAGS_FOLDER at
`<git-sync root>/current/airflow/dags`. Adding a DAG means adding a .py file in
this directory - no ConfigMap regeneration or Airflow redeploy is needed.
"""
import json
import urllib.request
from datetime import datetime

from airflow import DAG
from airflow.operators.python import PythonOperator


def check_bankops():
    req = urllib.request.Request(
        "https://bankops.royalai.dev/metrics.json",
        headers={"User-Agent": "velura-airflow/1.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.load(resp)
    missing = [k for k in ("replay", "batch", "stream", "feast", "bridge", "shadow") if k not in data]
    if missing:
        raise ValueError(f"missing metrics: {missing}")
    if data["replay"].get("total", 0) <= 0:
        raise ValueError("replay total is zero")
    return {"replay_total": data["replay"]["total"], "shadow_candidate": data["shadow"].get("candidate")}


with DAG(
    dag_id="velura_bankops_health",
    description="Verify BankOps public aggregate metrics hourly",
    schedule="0 * * * *",
    start_date=datetime(2026, 12, 1),
    catchup=False,
    max_active_runs=1,
    tags=["velura", "bankops"],
) as dag:
    PythonOperator(task_id="check_dashboard_metrics", python_callable=check_bankops)
