"""Velura data-platform housekeeping DAG (G10: stale pods, CronJob policy, model drift).

Runs every 30 minutes and keeps the platform clean and alertable:

  ttl_cleanup_pods   : deletes pods that are finished (Succeeded/Failed) and older
                       than the TTL (24h / 6h) or stuck in Unknown (2h) in the
                       project namespaces (velura-sim, data-platform, kubeflow,
                       datahub). Running pods are never touched.
  cronjob_policy_audit : every active CronJob must use concurrencyPolicy=Forbid
                       and declare backoffLimit; any drift fails the task so the
                       policy is enforced by CI-runtime instead of review only.
  drift_alert        : polls the read-only drift-api (/v1/drift) and raises
                       CardFraudModelDrift in Alertmanager when feature PSI > 0.2
                       or the classification leaves HEALTHY; resolves the alert
                       again when the model is healthy.

RBAC: k8s/data-platform/18-airflow-pipeline-rbac.yaml (SA data-platform/airflow; namespaced
Roles only, no cluster-scoped permissions).
"""
from __future__ import annotations

import json
import os
import ssl
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from airflow import DAG
from airflow.decorators import task
from airflow.exceptions import AirflowException

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
DRIFT_API = "http://drift-api.risk-hotpath.svc.cluster.local:8002/v1/drift"
ALERTMANAGER = "http://alertmanager.observability.svc.cluster.local:9093"
RUNBOOK = "https://github.com/Royal2005-coder/velura-platform-iac-gitops/blob/main/docs/runbooks/card-fraud-pipeline.md"
POD_TTL_NAMESPACES = ["velura-sim", "data-platform", "kubeflow", "datahub"]
AUDIT_NAMESPACES = ["velura-sim", "data-platform", "kubeflow", "datahub", "velura-vault"]
TTL_SUCCEEDED = timedelta(hours=24)
TTL_FAILED = timedelta(hours=6)
TTL_UNKNOWN = timedelta(hours=2)
PSI_THRESHOLD = 0.2


def _k8s(method, path, timeout=30):
    token = open(os.path.join(SA_DIR, "token")).read().strip()
    req = urllib.request.Request(
        "https://kubernetes.default.svc" + path,
        method=method,
        headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, context=ssl.create_default_context(cafile=os.path.join(SA_DIR, "ca.crt")),
                                    timeout=timeout) as resp:
            payload = resp.read().decode()
            return json.loads(payload) if payload else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise AirflowException("k8s %s %s -> HTTP %s: %s" % (method, path, exc.code, detail))


def _parse_ts(value):
    if not value:
        return None
    return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def _pod_finished_at(pod):
    stamps = []
    for cs in pod.get("status", {}).get("containerStatuses", []) or []:
        fin = (cs.get("state", {}).get("terminated") or {}).get("finishedAt")
        if fin:
            stamps.append(_parse_ts(fin))
    if stamps:
        return max(stamps)
    return _parse_ts(pod.get("status", {}).get("startTime"))


def _alertmanager_push(alert):
    req = urllib.request.Request(
        ALERTMANAGER + "/api/v2/alerts",
        data=json.dumps([alert]).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        resp.read()


default_args = {
    "owner": "platform-team",
    "retries": 1,
    "retry_delay": timedelta(minutes=2),
}

with DAG(
    dag_id="velura_housekeeping",
    description="Data-platform housekeeping: pod TTL cleanup, CronJob policy audit, model drift alerting",
    schedule="*/30 * * * *",
    start_date=datetime(2026, 12, 24),
    catchup=False,
    max_active_runs=1,
    default_args=default_args,
    tags=["velura", "platform", "housekeeping", "mlops"],
) as dag:

    @task
    def ttl_cleanup_pods():
        now = datetime.now(timezone.utc)
        deleted, kept = [], 0
        for ns in POD_TTL_NAMESPACES:
            pods = _k8s("GET", "/api/v1/namespaces/%s/pods" % ns).get("items", [])
            for pod in pods:
                name = pod["metadata"]["name"]
                phase = pod.get("status", {}).get("phase")
                finished = _pod_finished_at(pod)
                if phase == "Succeeded" and finished and now - finished > TTL_SUCCEEDED:
                    reason = "Succeeded>24h"
                elif phase == "Failed" and finished and now - finished > TTL_FAILED:
                    reason = "Failed>6h"
                elif phase == "Unknown" and finished and now - finished > TTL_UNKNOWN:
                    reason = "Unknown>2h"
                else:
                    kept += 1
                    continue
                _k8s("DELETE", "/api/v1/namespaces/%s/pods/%s?gracePeriodSeconds=0" % (ns, name))
                deleted.append({"namespace": ns, "pod": name, "phase": phase, "reason": reason})
        print("ttl_cleanup_pods deleted=%d kept=%d" % (len(deleted), kept))
        return {"deleted": deleted, "kept": kept}

    @task
    def cronjob_policy_audit():
        violations, checked = [], 0
        for ns in AUDIT_NAMESPACES:
            jobs = _k8s("GET", "/apis/batch/v1/namespaces/%s/cronjobs" % ns).get("items", [])
            for cj in jobs:
                name = cj["metadata"]["name"]
                spec = cj.get("spec", {})
                if spec.get("suspend"):
                    continue
                checked += 1
                if spec.get("concurrencyPolicy") != "Forbid":
                    violations.append("%s/%s concurrencyPolicy=%s" % (ns, name, spec.get("concurrencyPolicy", "Allow(default)")))
                if spec.get("jobTemplate", {}).get("spec", {}).get("backoffLimit") is None:
                    violations.append("%s/%s backoffLimit unset" % (ns, name))
        if violations:
            raise AirflowException("CronJob policy violations: %s" % violations)
        return {"active_cronjobs_checked": checked, "violations": []}

    @task
    def drift_alert():
        with urllib.request.urlopen(DRIFT_API, timeout=15) as resp:
            report = json.load(resp)
        psi = float(report.get("feature_psi", 0.0))
        classification = str(report.get("classification", "UNKNOWN")).upper()
        severity = str(report.get("severity", "INFO")).upper()
        drifting = psi > PSI_THRESHOLD or classification not in ("HEALTHY", "OK") or severity in ("HIGH", "CRITICAL")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        alert = {
            "labels": {
                "alertname": "CardFraudModelDrift",
                "model": str(report.get("model_id", "unknown")),
                "severity": "warning",
                "pipeline": "velura_housekeeping",
            },
            "annotations": {
                "summary": "Fraud model drift: psi=%s classification=%s" % (psi, classification),
                "description": "drift-api report: %s. PSI threshold %.2f. Investigate feature distribution shift and retrain/rollback. Runbook: %s"
                               % (json.dumps(report), PSI_THRESHOLD, RUNBOOK),
                "runbook_url": RUNBOOK,
            },
            "startsAt": now,
        }
        if not drifting:
            alert["endsAt"] = now  # resolve the alert again
        _alertmanager_push(alert)
        return {"drifting": drifting, "feature_psi": psi, "classification": classification,
                "severity": severity, "pr_auc_drop": report.get("pr_auc_drop")}

    ttl_cleanup_pods()
    cronjob_policy_audit()
    drift_alert()
