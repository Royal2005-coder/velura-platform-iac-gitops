"""Card-fraud-platform lakehouse pipeline (project #1 on the Velura data platform).

Orchestrates the full DataOps flow for the core-banking CDC lakehouse:

    ensure_cdc_running -> check_cdc_sources -> wait_trino_ready
        -> extract_table[6] -> dbt_build_silver -> dbt_build_gold
        -> dq_gate -> publish_catalog -> notify

* ensure_cdc_running : self-heal step. Reads the Debezium connector status and,
                    when the connector or a task is not RUNNING, restarts it
                    through the Kafka Connect REST API (includeTasks=true),
                    polling up to 120s until every task is RUNNING again.
* wait_trino_ready: polls Trino /v1/info until the coordinator reports
                    starting=false, so dbt/Trino never hit 'Connection refused'
                    right after a Trino restart.

* extract_table   : per-table profiling of the bronze Iceberg mirror through
                    Trino (rows, distinct business keys, duplicate ratio, max
                    CDC timestamp). Dynamic task mapping over the 6 tables.
* dbt_build_*     : runs the dbt project from this repository in an isolated
                    Kubernetes Job (same image + git-sync init container as the
                    nightly velura-dbt-banking CronJob) with
                    `--select tag:card-fraud-silver|gold`, so `dbt build`
                    executes models AND tests as a hard gate.
* dq_gate         : cross-layer reconciliation (silver == alive bronze, gold
                    dims == silver, masked view exposes no raw PII).
* publish_catalog : emits the new silver/gold datasets and lineage edges
                    (bronze -> silver -> gold) into DataHub GMS.
* notify          : writes the run summary to the task log. Failures and SLA
                    misses are pushed to Alertmanager with a runbook URL.

Reliability: every task retries three times with exponential backoff; a failed run
raises CardFraudPipelineFailed and an SLA miss raises CardFraudPipelineSlaMiss.
Source of truth: this file in airflow/dags/ (git-sync sidecar), declared in
contracts/card-fraud.yaml.
"""
from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from airflow import DAG
from airflow.decorators import task
from airflow.exceptions import AirflowException

# --------------------------------------------------------------------------
# Endpoints (cluster-internal, no auth: Trino is ClusterIP-only, GMS has
# metadata auth disabled behind oauth2-proxy, Alertmanager is ClusterIP-only)
# --------------------------------------------------------------------------
TRINO = "http://trino.data-platform.svc.cluster.local:8080"
DEBEZIUM = "http://velura-debezium-connect.card-fraud.svc.cluster.local:8083"
GMS = "http://datahub-datahub-gms.datahub.svc.cluster.local:8080"
ALERTMANAGER = "http://alertmanager.observability.svc.cluster.local:9093"
CONNECTOR = "velura-core-banking-cdc"
RUNBOOK = "https://github.com/Royal2005-coder/velura-platform-iac-gitops/blob/main/docs/runbooks/card-fraud-pipeline.md"

# table -> business key used for duplicate profiling
TABLES = {
    "core_banking_customers": "customer_id",
    "core_banking_accounts": "account_id",
    "core_banking_cards": "card_id",
    "core_banking_merchants": "merchant_id",
    "core_banking_disputes": "dispute_id",
    "core_banking_ref_province_mapping": "old_province_code",
}

NS = "data-platform"
SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
DBT_IMAGE = "ghcr.io/royal2005-coder/velura-dbt-trino:1.12.0"
GIT_SYNC_IMAGE = "registry.k8s.io/git-sync/git-sync:v4.3.0"
REPO_URL = "https://github.com/Royal2005-coder/velura-platform-iac-gitops.git"

BRONZE_URN = "urn:li:dataset:(urn:li:dataPlatform:velura,lakehouse/card_fraud/{},PROD)"
SILVER_URN = "urn:li:dataset:(urn:li:dataPlatform:velura,lakehouse/analytics_card_fraud_silver/{},PROD)"
GOLD_URN = "urn:li:dataset:(urn:li:dataPlatform:velura,lakehouse/analytics_card_fraud_gold/{},PROD)"
DOMAIN_URN = "urn:li:domain:card-fraud-platform"
TAG_URN = "urn:li:tag:card-fraud-platform"
PII_TAG_URN = "urn:li:tag:PII"
OWNERS = [
    {"owner": "urn:li:corpuser:__datahub_system", "type": "TECHNICAL_OWNER"},
    {"owner": "urn:li:corpuser:admin", "type": "BUSINESS_OWNER"},
]


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------
def _http(url, data=None, headers=None, method=None, timeout=30, cafile=None):
    ctx = ssl.create_default_context(cafile=cafile) if cafile else None
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
        return resp.read().decode()


def _trino(sql, schema="card_fraud"):
    """Run one SQL statement through the Trino REST API and return all rows."""
    headers = {
        "X-Trino-User": "svc_airflow",
        "X-Trino-Catalog": "lakehouse",
        "X-Trino-Schema": schema,
        "Content-Type": "text/plain",
    }
    data = json.loads(_http(TRINO + "/v1/statement", sql.encode(), headers, "POST"))
    rows = []
    for _ in range(240):
        if "error" in data:
            raise AirflowException("Trino error: %s" % data["error"].get("message"))
        if data.get("data"):
            rows.extend(data["data"])
        nxt = data.get("nextUri")
        if not nxt:
            return rows
        time.sleep(0.3)
        data = json.loads(_http(nxt))
    raise AirflowException("Trino query timed out: %s" % sql[:120])


def _trino_row(sql, schema="card_fraud"):
    rows = _trino(sql, schema)
    if not rows:
        raise AirflowException("Trino returned no rows for: %s" % sql[:160])
    return rows[0]


def _push_alert(alertname, labels, summary, description, severity="warning"):
    body = [{
        "labels": dict({"alertname": alertname, "severity": severity, "pipeline": "card_fraud_pipeline"}, **labels),
        "annotations": {"summary": summary, "description": description, "runbook_url": RUNBOOK},
        "startsAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }]
    try:
        _http(ALERTMANAGER + "/api/v2/alerts", json.dumps(body).encode(),
              {"Content-Type": "application/json"}, "POST", timeout=10)
    except Exception as exc:  # never mask the original task failure
        print("alertmanager push failed: %s" % exc)


def _on_failure(context):
    ti = context.get("task_instance")
    _push_alert(
        "CardFraudPipelineFailed",
        {"dag_id": context["dag"].dag_id, "task_id": ti.task_id if ti else "unknown"},
        "card_fraud_pipeline task failed: %s" % (ti.task_id if ti else "unknown"),
        "Run: %s, logical_date=%s, try=%s. Check task log, dbt Job log and Trino query history. Runbook: %s"
        % (context.get("run_id"), context.get("logical_date"), context.get("ti", ti).try_number if ti else "?",
           RUNBOOK),
    )


def _on_sla_miss(dag, task_list, blocking_task_list, slas, blocking_tis):
    _push_alert(
        "CardFraudPipelineSlaMiss",
        {"dag_id": dag.dag_id},
        "card_fraud_pipeline SLA missed",
        "Tasks past SLA: %s" % ", ".join(sorted(t.task_id for t in task_list)),
        severity="warning",
    )


# --------------------------------------------------------------------------
# Kubernetes helpers: run dbt stages as isolated Jobs (same spec as
# k8s/data-platform/12-dbt.yaml) and wait for completion.
# --------------------------------------------------------------------------
def _k8s(method, path, body=None, timeout=30, raw=False):
    token = open(os.path.join(SA_DIR, "token")).read().strip()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        "https://kubernetes.default.svc" + path,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, context=ssl.create_default_context(cafile=os.path.join(SA_DIR, "ca.crt")),
                                    timeout=timeout) as resp:
            payload = resp.read().decode()
            if raw:
                return payload
            return json.loads(payload) if payload else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:400]
        raise AirflowException("k8s %s %s -> HTTP %s: %s" % (method, path, exc.code, detail))


def _dbt_job_body(selector, suffix):
    env = [
        {"name": "HOME", "value": "/tmp"},
        {"name": "DBT_PROFILES_DIR", "value": "/workspace/current/dbt"},
        {"name": "DBT_TRINO_HOST", "value": "trino.data-platform.svc.cluster.local"},
        {"name": "DBT_TRINO_PORT", "value": "8080"},
        {"name": "DBT_TRINO_USER", "value": "svc_dbt"},
        {"name": "DBT_TRINO_METHOD", "value": "none"},
        {"name": "DBT_TRINO_SCHEME", "value": "http"},
        {"name": "DBT_TRINO_CATALOG", "value": "lakehouse"},
        {"name": "DBT_TRINO_SCHEMA", "value": "analytics"},
    ]
    pod_sc = {"runAsNonRoot": True, "runAsUser": 1001, "runAsGroup": 1001, "fsGroup": 1001,
              "seccompProfile": {"type": "RuntimeDefault"}}
    ctr_sc = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "generateName": "velura-dbt-%s-" % suffix,
            "namespace": NS,
            "labels": {"app": "velura-dbt-airflow", "velura.io/dag": "card_fraud_pipeline"},
        },
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": 900,
            "ttlSecondsAfterFinished": 1800,
            "template": {
                "metadata": {"labels": {"app": "velura-dbt-airflow", "velura.io/dag": "card_fraud_pipeline"}},
                "spec": {
                    "restartPolicy": "Never",
                    "automountServiceAccountToken": False,
                    "imagePullSecrets": [{"name": "ghcr-pull"}],
                    "securityContext": pod_sc,
                    "initContainers": [{
                        "name": "git-sync",
                        "image": GIT_SYNC_IMAGE,
                        "args": ["--repo=" + REPO_URL, "--ref=main", "--depth=1", "--root=/workspace",
                                 "--link=current", "--one-time"],
                        "securityContext": ctr_sc,
                        "resources": {"requests": {"cpu": "10m", "memory": "24Mi"},
                                      "limits": {"cpu": "100m", "memory": "64Mi"}},
                        "volumeMounts": [{"name": "workspace", "mountPath": "/workspace"}],
                    }],
                    "containers": [{
                        "name": "dbt",
                        "image": DBT_IMAGE,
                        "args": ["build", "--project-dir", "/workspace/current/dbt", "--profiles-dir",
                                 "/workspace/current/dbt", "--target-path", "/tmp/dbt-target",
                                 "--log-path", "/tmp/dbt-logs", "--select", selector],
                        "env": env,
                        "securityContext": ctr_sc,
                        "resources": {"requests": {"cpu": "100m", "memory": "128Mi"},
                                      "limits": {"cpu": "500m", "memory": "512Mi"}},
                        "volumeMounts": [{"name": "workspace", "mountPath": "/workspace"},
                                         {"name": "tmp", "mountPath": "/tmp"}],
                    }],
                    "volumes": [{"name": "workspace", "emptyDir": {}}, {"name": "tmp", "emptyDir": {}}],
                },
            },
        },
    }


def _job_logs(job_name, tail=60):
    try:
        pods = _k8s("GET", "/api/v1/namespaces/%s/pods?labelSelector=job-name=%s" % (NS, job_name))
        chunks = []
        for pod in pods.get("items", []):
            pod_name = pod["metadata"]["name"]
            phase = pod.get("status", {}).get("phase")
            text = _k8s("GET", "/api/v1/namespaces/%s/pods/%s/log?container=dbt&tailLines=%d"
                        % (NS, pod_name, tail), raw=True)
            chunks.append("--- pod %s (%s) ---\n%s" % (pod_name, phase, text))
        return "\n".join(chunks) or "(no pods found for job %s)" % job_name
    except Exception as exc:
        return "(could not read job logs: %s)" % exc


def _run_dbt(selector, suffix, timeout=900):
    """Create a dbt Job, wait for it to finish, return (status, job_name)."""
    job = _k8s("POST", "/apis/batch/v1/namespaces/%s/jobs" % NS, _dbt_job_body(selector, suffix))
    name = job["metadata"]["name"]
    print("started dbt job %s for --select %s" % (name, selector))
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(5)
        cur = _k8s("GET", "/apis/batch/v1/namespaces/%s/jobs/%s" % (NS, name))
        status = cur.get("status", {})
        if status.get("succeeded", 0) >= 1:
            _k8s("DELETE", "/apis/batch/v1/namespaces/%s/jobs/%s?propagationPolicy=Background" % (NS, name))
            return {"job": name, "selector": selector, "result": "succeeded"}
        if status.get("failed", 0) >= 1:
            logs = _job_logs(name)
            _k8s("DELETE", "/apis/batch/v1/namespaces/%s/jobs/%s?propagationPolicy=Background" % (NS, name))
            raise AirflowException("dbt job %s failed (--select %s). Last log lines:\n%s"
                                   % (name, selector, logs[-4000:]))
    _k8s("DELETE", "/apis/batch/v1/namespaces/%s/jobs/%s?propagationPolicy=Background" % (NS, name))
    raise AirflowException("dbt job %s timed out after %ss (--select %s)" % (name, timeout, selector))


# --------------------------------------------------------------------------
# DataHub helpers (same GMS proposal contract as scripts/datahub-sync/sync.py)
# --------------------------------------------------------------------------
def _gms_emit(entity_type, urn, aspect_name, aspect, failures):
    body = {"proposal": {
        "entityType": entity_type,
        "entityUrn": urn,
        "changeType": "UPSERT",
        "aspectName": aspect_name,
        "aspect": {"value": json.dumps(aspect, separators=(",", ":")), "contentType": "application/json"},
    }}
    try:
        _http(GMS + "/aspects?action=ingestProposal", json.dumps(body).encode(),
              {"Content-Type": "application/json"}, "POST", timeout=30)
    except Exception as exc:
        failures.append("%s %s: %s" % (urn, aspect_name, exc))


def _govern(urn, failures, extra_props=None):
    now_ms = int(time.time() * 1000)
    props = {"project": "card-fraud-platform"}
    if extra_props:
        props.update(extra_props)
    _gms_emit("dataset", urn, "ownership",
              {"owners": OWNERS, "lastModified": {"time": now_ms, "actor": "urn:li:corpuser:velura-airflow"}}, failures)
    _gms_emit("dataset", urn, "domains", {"domains": [DOMAIN_URN]}, failures)
    _gms_emit("dataset", urn, "globalTags", {"tags": [{"tag": TAG_URN}]}, failures)


# --------------------------------------------------------------------------
# DAG definition
# --------------------------------------------------------------------------
default_args = {
    "owner": "card-fraud-platform",
    "retries": 3,
    "retry_delay": timedelta(minutes=2),
    "retry_exponential_backoff": True,
    "max_retry_delay": timedelta(minutes=10),
    "on_failure_callback": _on_failure,
    "depends_on_past": False,
}

with DAG(
    dag_id="card_fraud_pipeline",
    description="Project #1 card-fraud-platform: CDC lakehouse extract -> silver -> gold -> DQ gate -> DataHub catalog",
    schedule="0 3 * * *",
    start_date=datetime(2026, 12, 24),
    catchup=False,
    max_active_runs=1,
    default_args=default_args,
    sla_miss_callback=_on_sla_miss,
    tags=["velura", "card-fraud", "dataops", "lakehouse"],
) as dag:

    @task(sla=timedelta(minutes=10))
    def ensure_cdc_running():
        """Self-heal Debezium before the hard gate: restart FAILED tasks via the
        Kafka Connect REST API, then poll until connector + tasks are RUNNING."""
        def _status():
            return json.loads(_http(DEBEZIUM + "/connectors/%s/status" % CONNECTOR, timeout=15))

        def _unhealthy(st):
            if st.get("connector", {}).get("state") != "RUNNING":
                return True
            tasks = st.get("tasks", [])
            return not tasks or any(t.get("state") != "RUNNING" for t in tasks)

        st = _status()
        actions = []
        if _unhealthy(st):
            failed_tasks = [t["id"] for t in st.get("tasks", []) if t.get("state") != "RUNNING"]
            actions.append("restart connector=%s tasks=%s (states before: connector=%s tasks=%s)"
                           % (CONNECTOR, failed_tasks, st.get("connector", {}).get("state"),
                              [t.get("state") for t in st.get("tasks", [])]))
            for query in ("?includeTasks=true&onlyFailed=true", "?includeTasks=true"):
                try:
                    _http(DEBEZIUM + "/connectors/%s/restart%s" % (CONNECTOR, query), b"", {}, "POST", timeout=30)
                    actions.append("POST /restart%s -> 2xx" % query)
                    break
                except Exception as exc:
                    actions.append("POST /restart%s failed: %s" % (query, exc))
            deadline = time.time() + 120
            while time.time() < deadline:
                time.sleep(5)
                st = _status()
                if not _unhealthy(st):
                    break
        states = [t.get("state") for t in st.get("tasks", [])]
        print("ensure_cdc_running: connector=%s tasks=%s actions=%s"
              % (st.get("connector", {}).get("state"), states, actions))
        if _unhealthy(st):
            raise AirflowException("Debezium still not RUNNING after auto-restart: %s (actions=%s)"
                                   % (st, actions))
        return {"connector": CONNECTOR, "tasks": states, "actions": actions}

    @task(sla=timedelta(minutes=10))
    def wait_trino_ready():
        """Wait for Trino coordinator to report ready (guards dbt against
        'Connection refused' while the coordinator is still starting)."""
        deadline = time.time() + 300
        last = None
        while time.time() < deadline:
            try:
                info = json.loads(_http(TRINO + "/v1/info", timeout=10))
                if info.get("starting") is False and info.get("coordinator", True):
                    print("Trino ready: version=%s starting=%s" % (info.get("nodeVersion", {}).get("version"),
                                                                    info.get("starting")))
                    return {"trino": "ready", "version": info.get("nodeVersion", {}).get("version")}
                last = info
            except Exception as exc:
                last = str(exc)
            time.sleep(5)
        raise AirflowException("Trino not ready after 300s: %s" % (last,))

    @task(sla=timedelta(minutes=10))
    def check_cdc_sources():
        status = json.loads(_http(DEBEZIUM + "/connectors/%s/status" % CONNECTOR, timeout=15))
        if status.get("connector", {}).get("state") != "RUNNING":
            raise AirflowException("Debezium connector not RUNNING: %s" % status)
        states = [t.get("state") for t in status.get("tasks", [])]
        if not states or any(s != "RUNNING" for s in states):
            raise AirflowException("Debezium tasks not RUNNING: %s" % states)
        counts = {}
        for table in TABLES:
            n = int(_trino_row("SELECT count(*) FROM lakehouse.card_fraud.%s" % table)[0])
            if n <= 0:
                raise AirflowException("lakehouse.card_fraud.%s is empty" % table)
            counts[table] = n
        return {"connector": CONNECTOR, "tasks": states, "bronze_rows": counts}

    # NOTE: no SLA on this mapped task - Airflow rejects SLAs on dynamically mapped tasks.
    @task
    def extract_table(table: str, key: str):
        rows, keys, max_ts, min_ts = _trino_row(
            "SELECT count(*), count(distinct %s), max(__ts_ms), min(__ts_ms) FROM lakehouse.card_fraud.%s"
            % (key, table))
        if rows <= 0:
            raise AirflowException("bronze table %s has no rows" % table)
        return {
            "table": table, "key": key, "rows": rows, "distinct_keys": keys,
            "duplicate_ratio": round(1 - (keys / rows), 4) if rows else 0.0,
            "max_cdc_ts_ms": max_ts, "min_cdc_ts_ms": min_ts,
        }

    @task(sla=timedelta(minutes=25))
    def dbt_build_silver():
        return _run_dbt("tag:card-fraud-silver", "silver")

    @task(sla=timedelta(minutes=25))
    def dbt_build_gold():
        return _run_dbt("tag:card-fraud-gold", "gold")

    @task(sla=timedelta(minutes=10))
    def dq_gate():
        checks = {}
        cust = _trino_row(
            "WITH ranked AS ("
            " SELECT customer_id, __op,"
            "        coalesce(nullif(lower(trim(__deleted)), ''), 'false') = 'true' AS is_deleted,"
            "        row_number() over (partition by customer_id"
            "          order by __ts_ms desc, updated_ts desc,"
            "                   case __op when 'd' then 3 when 'u' then 2 when 'c' then 1 else 0 end desc) AS rn"
            " FROM lakehouse.card_fraud.core_banking_customers)"
            " SELECT (SELECT count(*) FROM ranked WHERE rn = 1 AND is_deleted = false AND __op <> 'd') AS expected,"
            "        (SELECT count(*) FROM lakehouse.analytics_card_fraud_silver.silver_customers) AS silver,"
            "        (SELECT count(*) FROM lakehouse.analytics_card_fraud_gold.dim_customers) AS gold")
        checks["customers_reconcile"] = {"expected_alive_bronze": cust[0], "silver": cust[1], "gold": cust[2],
                                         "ok": cust[0] == cust[1] == cust[2]}
        disp = _trino_row(
            "SELECT (SELECT count(distinct dispute_id) FROM lakehouse.card_fraud.core_banking_disputes WHERE __op <> 'd'),"
            "       (SELECT count(*) FROM lakehouse.analytics_card_fraud_silver.silver_disputes),"
            "       (SELECT count(*) FROM lakehouse.analytics_card_fraud_gold.fct_disputes)")
        checks["disputes_reconcile"] = {"expected": disp[0], "silver": disp[1], "gold": disp[2],
                                        "ok": disp[0] == disp[1] == disp[2]}
        cards = _trino_row(
            "SELECT (SELECT count(*) FROM lakehouse.analytics_card_fraud_silver.silver_cards),"
            "       (SELECT count(*) FROM lakehouse.analytics_card_fraud_gold.dim_cards),"
            "       (SELECT count(*) FROM lakehouse.analytics_card_fraud_silver.silver_accounts),"
            "       (SELECT count(*) FROM lakehouse.analytics_card_fraud_gold.dim_accounts)")
        checks["cards_accounts_reconcile"] = {"silver_cards": cards[0], "dim_cards": cards[1],
                                              "silver_accounts": cards[2], "dim_accounts": cards[3],
                                              "ok": cards[0] == cards[1] and cards[2] == cards[3]}
        mask = _trino_row(
            "SELECT count(*),"
            "       count_if(full_name_masked IS NULL OR full_name_masked NOT LIKE '%***'),"
            "       count_if(dob_token IS NULL OR city_token IS NULL)"
            " FROM lakehouse.analytics_card_fraud_gold.v_customers_masked")
        checks["pii_mask_view"] = {"rows": mask[0], "raw_name_rows": mask[1], "unmasked_token_rows": mask[2],
                                   "ok": mask[1] == 0 and mask[2] == 0 and mask[0] == cust[2]}
        failed = [k for k, v in checks.items() if not v["ok"]]
        if failed:
            raise AirflowException("DQ gate failed: %s -> %s" % (failed, json.dumps(checks)))
        return checks

    @task(sla=timedelta(minutes=10))
    def publish_catalog():
        failures, soft = [], []
        silver = {
            "silver_customers": ("core_banking_customers", "customer_id", "Deduplicated current-state customers (tombstones removed)"),
            "silver_accounts": ("core_banking_accounts", "account_id", "Deduplicated current-state accounts"),
            "silver_cards": ("core_banking_cards", "card_id", "Deduplicated current-state cards"),
            "silver_merchants": ("core_banking_merchants", "merchant_id", "Deduplicated current-state merchants"),
            "silver_disputes": ("core_banking_disputes", "dispute_id", "Deduplicated current-state disputes (fraud labels)"),
            "silver_province_mapping": ("core_banking_ref_province_mapping", "old_province_code", "Deduplicated province mapping"),
        }
        for model, (bronze, key, desc) in silver.items():
            urn = SILVER_URN.format(model)
            _gms_emit("dataset", urn, "datasetProperties", {
                "name": "analytics_card_fraud_silver." + model,
                "description": desc + " - dbt silver model (dedupe on %s, latest __ts_ms wins)." % key,
                "customProperties": {"layer": "silver", "format": "iceberg", "project": "card-fraud-platform",
                                     "queryEngine": "trino", "dbtModel": model, "businessKey": key,
                                     "path": "iceberg://lakehouse.analytics_card_fraud_silver." + model},
            }, failures)
            _gms_emit("dataset", urn, "upstreamLineage", {
                "upstreams": [{"dataset": BRONZE_URN.format(bronze), "type": "TRANSFORMED"}]}, failures)
            _govern(urn, failures)

        gold = {
            "dim_customers": (["silver_customers"], "Current-state customer dimension (PII: full_name, dob, city)"),
            "dim_accounts": (["silver_accounts"], "Current-state account dimension"),
            "dim_cards": (["silver_cards", "silver_accounts"], "Current-state card dimension with owning customer_id"),
            "dim_merchants": (["silver_merchants"], "Current-state merchant dimension"),
            "dim_province_mapping": (["silver_province_mapping"], "Province mapping reference (63 -> 34 units)"),
            "fct_disputes": (["silver_disputes"], "Card dispute fact with confirmed-fraud flag"),
            "mart_customer_360": (["dim_customers", "dim_accounts", "dim_cards"], "Customer 360 mart: accounts, cards, credit exposure"),
            "v_customers_masked": (["dim_customers"], "PII-masked customer view (full_name first char + ***, dob/city sha256 token)"),
        }
        for model, (upstreams, desc) in gold.items():
            urn = GOLD_URN.format(model)
            _gms_emit("dataset", urn, "datasetProperties", {
                "name": "analytics_card_fraud_gold." + model,
                "description": desc + " - dbt gold model, project #1 card-fraud-platform.",
                "customProperties": {"layer": "gold", "format": "iceberg" if model != "v_customers_masked" else "view",
                                     "project": "card-fraud-platform", "queryEngine": "trino", "dbtModel": model,
                                     "path": "iceberg://lakehouse.analytics_card_fraud_gold." + model},
            }, failures)
            _gms_emit("dataset", urn, "upstreamLineage", {
                "upstreams": [{"dataset": SILVER_URN.format(u), "type": "TRANSFORMED"} for u in upstreams]}, failures)
            _govern(urn, failures)

        # PII classification as DataHub tag + field-level tags on dim_customers
        _gms_emit("tag", PII_TAG_URN, "tagProperties",
                  {"name": "PII", "description": "Personally identifiable information - restrict access, use masked view"}, failures)
        str_type = {"type": {"com.linkedin.schema.StringType": {}}}
        long_type = {"type": {"com.linkedin.schema.NumberType": {}}}
        fields = [
            {"fieldPath": "customer_id", "type": str_type, "nativeDataType": "varchar", "nullable": False,
             "description": "Business key"},
            {"fieldPath": "full_name", "type": str_type, "nativeDataType": "varchar", "nullable": False,
             "description": "PII: customer legal name", "globalTags": {"tags": [{"tag": PII_TAG_URN}]}},
            {"fieldPath": "dob", "type": long_type, "nativeDataType": "bigint", "nullable": True,
             "description": "PII: date of birth token", "globalTags": {"tags": [{"tag": PII_TAG_URN}]}},
            {"fieldPath": "city", "type": str_type, "nativeDataType": "varchar", "nullable": True,
             "description": "PII: residence city", "globalTags": {"tags": [{"tag": PII_TAG_URN}]}},
            {"fieldPath": "income_band", "type": str_type, "nativeDataType": "varchar", "nullable": True,
             "description": "Sensitive: income band"},
            {"fieldPath": "risk_tier", "type": str_type, "nativeDataType": "varchar", "nullable": True,
             "description": "Sensitive: customer risk tier"},
            {"fieldPath": "kyc_level", "type": long_type, "nativeDataType": "bigint", "nullable": True,
             "description": "KYC level"},
            {"fieldPath": "updated_ts", "type": long_type, "nativeDataType": "bigint", "nullable": True,
             "description": "Source updated timestamp (epoch micros)"},
        ]
        schema = {"schemaName": "dim_customers", "platform": "urn:li:dataPlatform:velura", "version": 0, "hash": "",
                  "platformSchema": {"documentSchema": ""}, "fields": fields}
        _gms_emit("dataset", GOLD_URN.format("dim_customers"), "schemaMetadata", schema, soft)
        if failures:
            raise AirflowException("DataHub catalog publish failed: %s" % failures)
        return {"datasets": len(silver) + len(gold), "soft_failures": soft}

    @task(sla=timedelta(minutes=5), trigger_rule="all_success")
    def notify(check, extract, silver, gold, gate, catalog):
        summary = {
            "pipeline": "card_fraud_pipeline",
            "bronze": {e["table"]: {"rows": e["rows"], "distinct_keys": e["distinct_keys"],
                                    "duplicate_ratio": e["duplicate_ratio"]} for e in extract},
            "silver_job": silver["job"], "gold_job": gold["job"],
            "dq_gate": {k: v["ok"] for k, v in gate.items()},
            "catalog_datasets": catalog["datasets"],
        }
        print("CARD_FRAUD_PIPELINE_SUMMARY " + json.dumps(summary))
        return summary

    heal = ensure_cdc_running()
    src = check_cdc_sources()
    trino_up = wait_trino_ready()
    ext = extract_table.expand(table=list(TABLES.keys()), key=list(TABLES.values()))
    sil = dbt_build_silver()
    gld = dbt_build_gold()
    gate = dq_gate()
    cat = publish_catalog()
    done = notify(src, ext, sil, gld, gate, cat)

    heal >> src >> trino_up >> ext >> sil >> gld >> gate >> cat >> done
