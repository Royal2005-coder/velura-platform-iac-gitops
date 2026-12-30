"""Unit tests for the data-platform alert rules (expressions + schema).

Evaluates the PromQL expressions in observability/alert-rules/velura-data-platform.yaml
against synthetic metric samples with a tiny evaluator covering the selector and
threshold forms used by these rules.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

RULES_FILE = Path(__file__).resolve().parent.parent / "observability" / "alert-rules" / "velura-data-platform.yaml"
NOW = 1_800_000_000

_MATCHER_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*(=~|!~|!=|=)\s*"([^"]*)"')
_SIMPLE_RE = re.compile(
    r"^(?P<metric>[a-zA-Z_:][a-zA-Z0-9_:]*)\{(?P<sel>[^}]*)\}\s*(?P<op><=|>=|<|>)\s*(?P<thr>-?[\d.]+)$"
)
_TIME_RE = re.compile(
    r"^\(?\s*time\(\)\s*-\s*(?P<metric>[a-zA-Z_:][a-zA-Z0-9_:]*)\{(?P<sel>[^}]*)\}\s*"
    r"(?P<op><=|>=|<|>)\s*(?P<thr>-?[\d.]+)\s*\)?$"
)


def _rules() -> dict[str, dict]:
    doc = yaml.safe_load(RULES_FILE.read_text(encoding="utf-8"))
    return {r["alert"]: r for g in doc["groups"] for r in g["rules"]}


def _matches(selector: str, labels: dict[str, str]) -> bool:
    for key, op, expected in _MATCHER_RE.findall(selector):
        value = str(labels.get(key, ""))
        if op == "=" and value != expected:
            return False
        if op == "!=" and value == expected:
            return False
        if op == "=~" and not re.fullmatch(expected, value):
            return False
        if op == "!~" and re.fullmatch(expected, value):
            return False
    return True


def _compare(op: str, left: float, right: float) -> bool:
    return {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[op]


def evaluate(expr: str, samples: list[tuple[dict[str, str], float]], now: int = NOW) -> list[dict[str, str]]:
    """Return the label sets of samples for which the alert expression is true."""
    expr = " ".join(expr.split())
    m = _TIME_RE.match(expr)
    if m:
        return [
            labels
            for labels, value in samples
            if _matches(m["sel"], labels) and _compare(m["op"], now - value, float(m["thr"]))
        ]
    m = _SIMPLE_RE.match(expr)
    assert m, f"unsupported expression form: {expr}"
    return [
        labels
        for labels, value in samples
        if _matches(m["sel"], labels) and _compare(m["op"], value, float(m["thr"]))
    ]


def test_expected_rules_and_metadata() -> None:
    rules = _rules()
    assert set(rules) == {
        "DataPlatformJobFailed",
        "DataPlatformCronJobStale",
        "DataPlatformWeeklyJobStale",
        "DataPlatformWorkloadUnavailable",
    }
    assert rules["DataPlatformJobFailed"]["labels"]["severity"] == "warning"
    assert rules["DataPlatformJobFailed"]["for"] == "5m"
    assert rules["DataPlatformCronJobStale"]["labels"]["severity"] == "critical"
    assert rules["DataPlatformCronJobStale"]["for"] == "15m"
    assert rules["DataPlatformWorkloadUnavailable"]["labels"]["severity"] == "critical"
    assert rules["DataPlatformWorkloadUnavailable"]["for"] == "10m"
    assert rules["DataPlatformWeeklyJobStale"]["labels"]["severity"] == "warning"
    assert rules["DataPlatformWeeklyJobStale"]["for"] == "30m"
    for rule in rules.values():
        assert rule["annotations"]["summary"] and rule["annotations"]["description"]


def test_job_failed_alert() -> None:
    expr = _rules()["DataPlatformJobFailed"]["expr"]
    samples = [
        ({"namespace": "data-platform", "job_name": "velura-backup-mlflow-28901234"}, 1),
        ({"namespace": "datahub", "job_name": "datahub-sync-1797773939"}, 1),
        ({"namespace": "kubeflow", "job_name": "velura-bank-fraud-train-28901"}, 2),
        ({"namespace": "datahub", "job_name": "datahub-sync-other"}, 1),  # namespace ok, job pattern ok
        ({"namespace": "velura-sim", "job_name": "velura-backup-mlflow-1"}, 1),  # wrong namespace
        ({"namespace": "data-platform", "job_name": "velura-backup-mlflow-9"}, 0),  # zero failures
        ({"namespace": "datahub", "job_name": "dh-netpol-test-1"}, 1),  # unrelated job
    ]
    fired = evaluate(expr, samples)
    fired_jobs = {(l["namespace"], l["job_name"]) for l in fired}
    assert fired_jobs == {
        ("data-platform", "velura-backup-mlflow-28901234"),
        ("datahub", "datahub-sync-1797773939"),
        ("kubeflow", "velura-bank-fraud-train-28901"),
        ("datahub", "datahub-sync-other"),
    }


def test_cronjob_stale_alert() -> None:
    expr = _rules()["DataPlatformCronJobStale"]["expr"]
    samples = [
        ({"namespace": "datahub", "cronjob": "velura-datahub-sync"}, NOW - 93601),  # stale
        ({"namespace": "data-platform", "cronjob": "velura-backup-mlflow"}, NOW - 95000),  # stale
        ({"namespace": "velura-vault", "cronjob": "vault-snapshot-backup"}, NOW - 93600),  # exactly 26h: not >
        ({"namespace": "data-platform", "cronjob": "velura-backup"}, NOW - 3600),  # fresh
        ({"namespace": "datahub", "cronjob": "unrelated-cron"}, NOW - 200000),  # not selected
    ]
    fired = evaluate(expr, samples)
    assert {(l["namespace"], l["cronjob"]) for l in fired} == {
        ("datahub", "velura-datahub-sync"),
        ("data-platform", "velura-backup-mlflow"),
    }
    # the weekly fraud-training job must NOT be selected by the daily rule
    weekly = [({"namespace": "kubeflow", "cronjob": "velura-bank-fraud-train"}, NOW - 200000)]
    assert evaluate(expr, weekly) == []


def test_weekly_cronjob_stale_alert() -> None:
    expr = _rules()["DataPlatformWeeklyJobStale"]["expr"]
    samples = [
        ({"namespace": "kubeflow", "cronjob": "velura-bank-fraud-train"}, NOW - 691201),  # stale
        ({"namespace": "kubeflow", "cronjob": "velura-bank-fraud-train"}, NOW - 691200),  # exactly 8d: not >
        ({"namespace": "kubeflow", "cronjob": "velura-bank-fraud-train"}, NOW - 500000),  # fresh
        ({"namespace": "data-platform", "cronjob": "velura-backup-mlflow"}, NOW - 200000),  # not selected
    ]
    fired = evaluate(expr, samples)
    assert {(l["namespace"], l["cronjob"]) for l in fired} == {("kubeflow", "velura-bank-fraud-train")}


def test_workload_unavailable_alert() -> None:
    expr = _rules()["DataPlatformWorkloadUnavailable"]["expr"]
    samples = [
        ({"namespace": "datahub", "deployment": "datahub-datahub-gms"}, 0),  # fires
        ({"namespace": "data-platform", "deployment": "airflow"}, 0),  # fires
        ({"namespace": "data-platform", "deployment": "cloudflared-dataplatform"}, 1),  # healthy
        ({"namespace": "datahub", "deployment": "opensearch-cluster-master"}, 0),  # not selected
        ({"namespace": "velura-sim", "deployment": "mlflow"}, 0),  # wrong namespace
    ]
    fired = evaluate(expr, samples)
    assert {(l["namespace"], l["deployment"]) for l in fired} == {
        ("datahub", "datahub-datahub-gms"),
        ("data-platform", "airflow"),
    }
