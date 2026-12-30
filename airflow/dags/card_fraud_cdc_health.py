"""Card-fraud-platform CDC health check (project #1 on the Velura data platform).

Verifies every half hour that:
  1. the Debezium connector `velura-core-banking-cdc` and its task are RUNNING;
  2. all 6 `lakehouse.card_fraud.core_banking_*` Iceberg tables are queryable
     through Trino and contain rows (the Debezium snapshot + streaming sink
     completed at least one commit).
Source of truth: this file in airflow/dags/ (git-sync sidecar), declared in
contracts/card-fraud.yaml.
"""
import json
import time
import urllib.request
from datetime import datetime

from airflow import DAG
from airflow.operators.python import PythonOperator

TRINO = "http://trino.data-platform.svc.cluster.local:8080"
DEBEZIUM = "http://velura-debezium-connect.card-fraud.svc.cluster.local:8083"
CONNECTOR = "velura-core-banking-cdc"
TABLES = [
    "core_banking_customers",
    "core_banking_accounts",
    "core_banking_cards",
    "core_banking_merchants",
    "core_banking_ref_province_mapping",
    "core_banking_disputes",
]


def _trino_scalar(sql: str):
    req = urllib.request.Request(
        TRINO + "/v1/statement",
        data=sql.encode(),
        headers={
            "X-Trino-User": "svc_airflow",
            "X-Trino-Catalog": "lakehouse",
            "X-Trino-Schema": "card_fraud",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    for _ in range(60):
        if "error" in data:
            raise RuntimeError(f"Trino error: {data['error'].get('message')}")
        rows = data.get("data")
        if rows:
            return rows[0][0]
        nxt = data.get("nextUri")
        if not nxt:
            break
        time.sleep(0.5)
        with urllib.request.urlopen(nxt, timeout=30) as resp:
            data = json.load(resp)
    raise RuntimeError(f"Trino returned no data for: {sql}")


def _connector_status():
    with urllib.request.urlopen(DEBEZIUM + f"/connectors/{CONNECTOR}/status", timeout=15) as resp:
        return json.load(resp)


def _unhealthy(status):
    if status.get("connector", {}).get("state") != "RUNNING":
        return True
    states = [t.get("state") for t in status.get("tasks", [])]
    return not states or any(s != "RUNNING" for s in states)


def _restart_connector():
    """Kafka Connect REST: restart the connector and its failed tasks."""
    req = urllib.request.Request(
        DEBEZIUM + f"/connectors/{CONNECTOR}/restart?includeTasks=true&onlyFailed=true",
        data=b"", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status
    except Exception as exc:  # fall back to restarting everything
        req = urllib.request.Request(
            DEBEZIUM + f"/connectors/{CONNECTOR}/restart?includeTasks=true", data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            print(f"restart(onlyFailed) failed: {exc}; full restart -> {resp.status}")
            return resp.status


def check_card_fraud_cdc():
    status = _connector_status()
    healed = False
    if _unhealthy(status):
        print(f"Debezium unhealthy, restarting: connector={status.get('connector', {}).get('state')} "
              f"tasks={[t.get('state') for t in status.get('tasks', [])]}")
        _restart_connector()
        healed = True
        for _ in range(12):
            time.sleep(5)
            status = _connector_status()
            if not _unhealthy(status):
                break
    if status.get("connector", {}).get("state") != "RUNNING":
        raise ValueError(f"Debezium connector not RUNNING: {status}")
    task_states = [t.get("state") for t in status.get("tasks", [])]
    if not task_states or any(s != "RUNNING" for s in task_states):
        raise ValueError(f"Debezium tasks not RUNNING: {task_states}")

    counts = {}
    for table in TABLES:
        n = int(_trino_scalar(f"SELECT count(*) FROM lakehouse.card_fraud.{table}"))
        if n <= 0:
            raise ValueError(f"lakehouse.card_fraud.{table} is empty")
        counts[table] = n
    return {"connector": CONNECTOR, "tasks": task_states, "row_counts": counts}


with DAG(
    dag_id="card_fraud_cdc_health",
    description="Verify Debezium CDC connector and card_fraud lakehouse tables",
    schedule="*/30 * * * *",
    start_date=datetime(2026, 12, 21),
    catchup=False,
    max_active_runs=1,
    tags=["velura", "card-fraud", "cdc"],
) as dag:
    PythonOperator(task_id="check_card_fraud_cdc", python_callable=check_card_fraud_cdc)
