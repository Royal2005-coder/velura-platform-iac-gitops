"""VELURA Lakehouse Monitoring & 8-Group Model Degradation Taxonomy Evaluator."""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEGRADATION_TAXONOMY: tuple[str, ...] = (
    "DATA_DRIFT_COVARIATE",
    "CONCEPT_DRIFT",
    "LABEL_DRIFT_PREVALENCE",
    "DATA_QUALITY_DLQ_PIPELINE",
    "TRAINING_SERVING_SKEW",
    "CALIBRATION_DRIFT",
    "LATENCY_INFRA_DEGRADATION",
    "SUBGROUP_FAIRNESS_REGRESSION",
)

CRITICAL_GROUPS = frozenset({
    "TRAINING_SERVING_SKEW",
    "DATA_QUALITY_DLQ_PIPELINE",
    "LATENCY_INFRA_DEGRADATION",
    "CONCEPT_DRIFT",
})


def evaluate_degradation_signals(
    model_id: str,
    signals: Mapping[str, Any],
    *,
    detected_at_utc: str | None = None,
) -> list[dict[str, Any]]:
    """Evaluate telemetry against all 8 VELURA degradation groups (SPEC.md §3.5)."""
    ts = detected_at_utc or datetime.now(UTC).isoformat()
    feature_psi = float(signals.get("feature_psi", 0.0))
    pr_auc_drop = float(signals.get("pr_auc_drop", 0.0))
    prevalence_ratio = float(signals.get("prevalence_ratio", 1.0))
    dlq_rate = float(signals.get("dlq_rate", 0.0))
    currency_mapping_errors = int(signals.get("currency_mapping_errors", 0))
    schema_hash_mismatch = bool(signals.get("schema_hash_mismatch", False))
    skew_diff = float(signals.get("skew_diff", 0.0))
    ece = float(signals.get("ece", 0.0))
    brier_regression_pct = float(signals.get("brier_regression_pct", 0.0))
    redis_p95_ms = float(signals.get("redis_p95_ms", 0.0))
    scorer_p95_ms = float(signals.get("scorer_p95_ms", 0.0))
    fallback_rate = float(signals.get("fallback_rate", 0.0))
    subgroup_recall_drop = float(signals.get("subgroup_recall_drop", 0.0))

    events: list[dict[str, Any]] = []

    def _emit(
        group: str,
        metric_name: str,
        metric_value: float,
        threshold_value: float,
        recommended_action: str,
    ) -> None:
        events.append({
            "detected_at_utc": ts,
            "model_id": model_id,
            "degradation_group": group,
            "severity": "CRITICAL" if group in CRITICAL_GROUPS else "WARNING",
            "metric_name": metric_name,
            "metric_value": float(metric_value),
            "threshold_value": float(threshold_value),
            "recommended_action": recommended_action,
        })

    if feature_psi > 0.25 and pr_auc_drop <= 0.05:
        _emit(
            "DATA_DRIFT_COVARIATE",
            "max_feature_psi",
            feature_psi,
            0.25,
            "Monitor PR-AUC stability (e.g. Payday/sale_season shift); no emergency retrain.",
        )

    if feature_psi <= 0.25 and pr_auc_drop > 0.05:
        _emit(
            "CONCEPT_DRIFT",
            "pr_auc_drop",
            pr_auc_drop,
            0.05,
            "Trigger Colab GPU CT retraining on mature Log-and-Wait labels and run Gate 2 MRM.",
        )

    if prevalence_ratio > 2.0 or prevalence_ratio < 0.5:
        _emit(
            "LABEL_DRIFT_PREVALENCE",
            "prevalence_ratio",
            prevalence_ratio,
            2.0 if prevalence_ratio > 2.0 else 0.5,
            "Run M06 Platt/Isotonic recalibration and verify chargeback maturation window.",
        )

    if dlq_rate > 0.005 or currency_mapping_errors > 0:
        _emit(
            "DATA_QUALITY_DLQ_PIPELINE",
            "currency_mapping_errors" if currency_mapping_errors > 0 else "dlq_rate",
            float(currency_mapping_errors) if currency_mapping_errors > 0 else dlq_rate,
            0.0 if currency_mapping_errors > 0 else 0.005,
            "Inspect ISO-8583 DE49 currency mapping / Schema Registry & DLQ; do NOT retrain.",
        )

    if schema_hash_mismatch or skew_diff > 1e-9:
        _emit(
            "TRAINING_SERVING_SKEW",
            "schema_hash_mismatch" if schema_hash_mismatch else "skew_diff",
            1.0 if schema_hash_mismatch else skew_diff,
            0.0 if schema_hash_mismatch else 1e-9,
            "Halt challenger promotion; inspect Dual-Plane Feature Contract & Decision Journal.",
        )

    if ece > 0.03 or brier_regression_pct > 20.0:
        _emit(
            "CALIBRATION_DRIFT",
            "ece" if ece > 0.03 else "brier_regression_pct",
            ece if ece > 0.03 else brier_regression_pct,
            0.03 if ece > 0.03 else 20.0,
            "Recalibrate M06 probabilities on mature validation slice and verify ECE <= 0.02.",
        )

    if redis_p95_ms > 50.0 or scorer_p95_ms > 120.0 or fallback_rate > 0.01:
        if scorer_p95_ms > 120.0:
            m_name, m_val, m_thr = "scorer_p95_ms", scorer_p95_ms, 120.0
        elif redis_p95_ms > 50.0:
            m_name, m_val, m_thr = "redis_p95_ms", redis_p95_ms, 50.0
        else:
            m_name, m_val, m_thr = "fallback_rate", fallback_rate, 0.01
        _emit(
            "LATENCY_INFRA_DEGRADATION",
            m_name,
            m_val,
            m_thr,
            "Inspect Feast Redis & KServe ONNX pods via Coroot/Prometheus; verify <120ms breaker.",
        )

    if subgroup_recall_drop > 0.05:
        _emit(
            "SUBGROUP_FAIRNESS_REGRESSION",
            "subgroup_recall_drop",
            subgroup_recall_drop,
            0.05,
            "Audit slice metrics in 11_subgroup_fairness_slice.json and rebalance calibration.",
        )

    if not events:
        events.append({
            "detected_at_utc": ts,
            "model_id": model_id,
            "degradation_group": "HEALTHY",
            "severity": "INFO",
            "metric_name": "all_dimensions",
            "metric_value": 0.0,
            "threshold_value": 0.0,
            "recommended_action": "Continue routine Lakehouse Monitoring and Canary observation.",
        })

    return events


def evaluate_portfolio_health(
    catalog: str,
    model_signals: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Evaluate monitoring signals across M01-M06 and return structured events & summary."""
    all_events: list[dict[str, Any]] = []
    critical_count = 0
    warning_count = 0
    info_count = 0

    for entry in model_signals:
        model_id = str(entry["model_id"])
        events = evaluate_degradation_signals(
            model_id,
            entry,
            detected_at_utc=entry.get("detected_at_utc"),
        )
        for ev in events:
            if ev["severity"] == "CRITICAL":
                critical_count += 1
            elif ev["severity"] == "WARNING":
                warning_count += 1
            else:
                info_count += 1
        all_events.extend(events)

    return {
        "catalog": catalog,
        "groups_evaluated": list(DEGRADATION_TAXONOMY),
        "event_count": len(all_events),
        "critical_count": critical_count,
        "warning_count": warning_count,
        "info_count": info_count,
        "events": all_events,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Refresh VELURA Lakehouse Monitoring")
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--signals-json", default=None)
    parser.add_argument("--output-json", default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    signals = (
        json.loads(Path(args.signals_json).read_text(encoding="utf-8"))
        if args.signals_json
        else []
    )
    summary = evaluate_portfolio_health(args.catalog, signals)
    if args.output_json:
        out_path = Path(args.output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(
        f"[velura-lakehouse-monitoring] catalog={summary['catalog']} "
        f"groups={len(DEGRADATION_TAXONOMY)} events={summary['event_count']} "
        f"critical={summary['critical_count']} warning={summary['warning_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
