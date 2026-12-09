"""Unit tests for Databricks Lakeflow job & monitoring Python scripts."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "databricks" / "src"))

from jobs import medallion_etl, t1_reconciliation
from monitoring import lakehouse_monitoring


def test_medallion_etl_silver_gold_and_delayed_labels(tmp_path: Path) -> None:
    bronze = [
        {
            "auth_id": "auth-1",
            "stan": "000001",
            "rrn": "100000000001",
            "card_id": "card_abc",
            "amount_vnd": 1_500_000,
            "currency": "vnd",
            "channel": "ECOM",
            "decision": "approve",
            "score": 0.12,
            "feature_schema_hash": medallion_etl.FRAUD_MODEL_V1_SCHEMA_HASH,
            "feature_snapshot_json": {"amount": 1500000.0},
            "created_at_utc": "2026-12-01T02:15:00Z",
            "fineract_posting_id": "fin-1",
        },
        # Duplicate auth_id -> deduplicated
        {
            "auth_id": "auth-1",
            "stan": "000001",
            "rrn": "100000000001",
            "card_id": "card_abc",
            "amount_vnd": 1_500_000,
            "currency": "VND",
            "channel": "ecom",
            "created_at_utc": "2026-12-01T02:15:00Z",
        },
        # Immature / valid second txn
        {
            "auth_id": "auth-2",
            "stan": "000002",
            "rrn": "100000000002",
            "card_id": "card_xyz",
            "amount_vnd": 5_000_000,
            "currency": "USD",
            "channel": "pos",
            "decision": "step_up",
            "feature_schema_hash": "wrong_hash",
            "created_at_utc": "2026-12-01T10:00:00",
        },
        # Invalid bounds -> quarantined
        {
            "auth_id": "auth-bad",
            "stan": "000003",
            "rrn": "100000000003",
            "card_id": "card_bad",
            "amount_vnd": -100,
            "currency": "VND",
            "channel": "pos",
            "created_at_utc": "2026-12-01T11:00:00Z",
        },
    ]
    labels = [
        {
            "auth_id": "auth-1",
            "is_fraud": 1,
            "label_source": "chargeback",
            "dispute_reported_at_utc": "2026-12-05T00:00:00Z",
            "mature_at_utc": "2026-12-08T00:00:00Z",
            "label_as_of": "2026-12-08",
        },
        {
            "auth_id": "auth-2",
            "is_fraud": 0,
            "label_source": "window_mature",
            "mature_at_utc": "2026-12-20T00:00:00Z",
            "label_as_of": "2026-12-20",
        },
    ]

    in_path = tmp_path / "bronze.json"
    lbl_path = tmp_path / "labels.json"
    out_path = tmp_path / "etl_out.json"
    in_path.write_text(json.dumps(bronze), encoding="utf-8")
    lbl_path.write_text(json.dumps(labels), encoding="utf-8")

    rc = medallion_etl.main([
        "--catalog",
        "velura_dev",
        "--s3-bucket",
        "velura-dev-lakehouse",
        "--input-json",
        str(in_path),
        "--labels-json",
        str(lbl_path),
        "--as-of-utc",
        "2026-12-09T00:00:00Z",
        "--output-json",
        str(out_path),
    ])
    assert rc == 0

    out = json.loads(out_path.read_text(encoding="utf-8"))
    report = out["report"]
    assert report["silver_count"] == 2
    assert report["dedup_dropped_count"] == 1
    assert report["quarantined_count"] == 1
    assert report["labeled_count"] == 1
    assert report["immature_labels_skipped"] == 1
    assert report["fraud_positives_count"] == 1

    silver_by_id = {r["auth_id"]: r for r in out["silver"]}
    assert silver_by_id["auth-1"]["is_night"] == 1
    assert silver_by_id["auth-1"]["is_ecom"] == 1
    assert silver_by_id["auth-1"]["device_id"] == "-"
    assert silver_by_id["auth-1"]["schema_hash_valid"] is True
    assert silver_by_id["auth-2"]["is_foreign"] == 1
    assert silver_by_id["auth-2"]["schema_hash_valid"] is False

    gold_by_id = {r["auth_id"]: r for r in out["gold_fact_transaction"]}
    assert gold_by_id["auth-1"]["is_fraud"] == 1
    assert gold_by_id["auth-2"]["is_fraud"] is None


def test_t1_reconciliation_pass_and_discrepancy_detection(tmp_path: Path) -> None:
    fin = [
        {"external_id": "auth-1", "stan": "000001", "rrn": "100000000001", "amount_vnd": 1000, "currency": "VND"},
    ]
    jrn = [
        {"auth_id": "auth-1", "stan": "000001", "rrn": "100000000001", "amount_vnd": 1000, "currency": "VND"},
    ]
    dlt = [
        {"auth_id": "auth-1", "stan": "000001", "rrn": "100000000001", "amount_vnd": 1000, "currency": "VND"},
    ]
    pass_res = t1_reconciliation.reconcile_t1(
        catalog="velura_prod",
        fineract_postings=fin,
        journal_records=jrn,
        delta_fact_transactions=dlt,
    )
    assert pass_res.ok and pass_res.status == "PASS" and pass_res.variance_count == 0

    # Inject duplicate, field mismatch, and missing record
    fin_bad = [
        *fin,
        {"external_id": "auth-1", "stan": "000001", "rrn": "100000000001", "amount_vnd": 1000, "currency": "VND"},
        {"external_id": "auth-2", "stan": "000002", "rrn": "100000000002", "amount_vnd": 2000, "currency": "VND"},
    ]
    jrn_bad = [
        *jrn,
        {"auth_id": "auth-2", "stan": "000002", "rrn": "100000000002", "amount_vnd": 2500, "currency": "VND"},
        {"auth_id": "auth-3", "stan": "000003", "rrn": "100000000003", "amount_vnd": 3000, "currency": "VND"},
    ]
    dlt_bad = [
        *dlt,
        {"auth_id": "auth-2", "stan": "000002", "rrn": "100000000002", "amount_vnd": 2000, "currency": "VND"},
    ]

    fin_p = tmp_path / "fin.json"
    jrn_p = tmp_path / "jrn.json"
    dlt_p = tmp_path / "dlt.json"
    out_p = tmp_path / "recon.json"
    fin_p.write_text(json.dumps(fin_bad), encoding="utf-8")
    jrn_p.write_text(json.dumps(jrn_bad), encoding="utf-8")
    dlt_p.write_text(json.dumps(dlt_bad), encoding="utf-8")

    rc = t1_reconciliation.main([
        "--catalog",
        "velura_prod",
        "--fineract-json",
        str(fin_p),
        "--journal-json",
        str(jrn_p),
        "--delta-json",
        str(dlt_p),
        "--output-json",
        str(out_p),
        "--fail-on-variance",
    ])
    assert rc == 1
    recon = json.loads(out_p.read_text(encoding="utf-8"))
    assert recon["status"] == "FAIL"
    assert recon["duplicate_fineract_auth_ids"] == ["auth-1"]
    assert recon["field_mismatches"][0]["auth_id"] == "auth-2"
    assert recon["field_mismatches"][0]["field"] == "amount_vnd"
    assert "auth-3" in recon["unmatched_fineract"]
    assert "auth-3" in recon["unmatched_delta"]


def test_lakehouse_monitoring_evaluates_8_groups_and_info_healthy(tmp_path: Path) -> None:
    signals = [
        # Healthy model -> INFO
        {"model_id": "M01", "feature_psi": 0.05, "pr_auc_drop": 0.0, "ece": 0.01},
        # Payday peak -> DATA_DRIFT_COVARIATE (WARNING)
        {"model_id": "M02", "feature_psi": 0.35, "pr_auc_drop": 0.01},
        # Currency mapping bug -> DATA_QUALITY_DLQ_PIPELINE (CRITICAL)
        {"model_id": "M03", "currency_mapping_errors": 12, "dlq_rate": 0.02},
        # Skew + latency + fairness + calibration + concept drift + prevalence
        {
            "model_id": "M04",
            "feature_psi": 0.10,
            "pr_auc_drop": 0.08,
            "prevalence_ratio": 2.5,
            "schema_hash_mismatch": True,
            "ece": 0.04,
            "scorer_p95_ms": 150.0,
            "subgroup_recall_drop": 0.09,
        },
    ]

    sig_p = tmp_path / "signals.json"
    out_p = tmp_path / "monitoring.json"
    sig_p.write_text(json.dumps(signals), encoding="utf-8")

    rc = lakehouse_monitoring.main([
        "--catalog",
        "velura_prod",
        "--signals-json",
        str(sig_p),
        "--output-json",
        str(out_p),
    ])
    assert rc == 0

    res = json.loads(out_p.read_text(encoding="utf-8"))
    assert len(res["groups_evaluated"]) == 8
    groups_seen = {ev["degradation_group"] for ev in res["events"]}
    assert set(lakehouse_monitoring.DEGRADATION_TAXONOMY).issubset(groups_seen)

    healthy_ev = next(ev for ev in res["events"] if ev["model_id"] == "M01")
    assert healthy_ev["degradation_group"] == "HEALTHY"
    assert healthy_ev["severity"] == "INFO"

    m02_ev = next(ev for ev in res["events"] if ev["model_id"] == "M02")
    assert m02_ev["degradation_group"] == "DATA_DRIFT_COVARIATE"
    assert m02_ev["severity"] == "WARNING"

    m03_ev = next(ev for ev in res["events"] if ev["model_id"] == "M03")
    assert m03_ev["degradation_group"] == "DATA_QUALITY_DLQ_PIPELINE"
    assert m03_ev["severity"] == "CRITICAL"
