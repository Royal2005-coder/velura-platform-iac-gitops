"""VELURA Medallion ETL (Bronze -> Silver -> Gold) Lakeflow task."""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

NO_DEVICE = "-"
FRAUD_MODEL_V1_SCHEMA_HASH = "1d096b978f0f8f1e5b44a3f3b1d24ac0f73c899c60828c410822a96691084cf8"
VALID_CHANNELS = frozenset({"ecom", "pos", "atm"})


@dataclass(frozen=True)
class MedallionETLReport:
    catalog: str
    s3_bucket: str
    bronze_count: int
    silver_count: int
    quarantined_count: int
    dedup_dropped_count: int
    gold_fact_count: int
    labeled_count: int
    immature_labels_skipped: int
    fraud_positives_count: int


def to_utc_datetime(ts: datetime | str | float | None) -> datetime | None:
    """Normalize timestamps (ISO string, naive datetime, or epoch s/ms) to tz-aware UTC."""
    if ts is None:
        return None
    if isinstance(ts, datetime):
        return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)
    if isinstance(ts, (int, float)):
        val = float(ts)
        if val > 1e12:
            val /= 1000.0
        return datetime.fromtimestamp(val, tz=UTC)
    if isinstance(ts, str):
        s = ts.strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    raise TypeError(f"Unsupported timestamp type: {type(ts)!r}")


def _is_valid_currency(code: Any) -> bool:
    return isinstance(code, str) and len(code) == 3 and code.isalpha() and code.isupper()


def normalize_bronze_to_silver(
    bronze_records: Iterable[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Clean, validate, normalize UTC/device/schema, and deduplicate Bronze into Silver records."""
    seen_auth_ids: set[str] = set()
    silver: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []
    dedup_dropped = 0

    for raw in bronze_records:
        auth_id = str(raw.get("auth_id") or "").strip()
        stan = str(raw.get("stan") or "").strip()
        rrn = str(raw.get("rrn") or "").strip()
        card_id = str(raw.get("card_id") or "").strip()
        currency = str(raw.get("currency") or "").strip().upper()
        channel = str(raw.get("channel") or "").strip().lower()

        try:
            amount_vnd = int(raw["amount_vnd"])
        except (KeyError, TypeError, ValueError):
            amount_vnd = -1

        created_dt = to_utc_datetime(raw.get("created_at_utc") or raw.get("request_ts"))

        if (
            not auth_id
            or not stan
            or not rrn
            or not card_id
            or amount_vnd <= 0
            or amount_vnd > 10_000_000_000
            or not _is_valid_currency(currency)
            or channel not in VALID_CHANNELS
            or created_dt is None
        ):
            quarantined.append({
                "auth_id": auth_id or None,
                "reason": "BRONZE_SCHEMA_OR_BOUNDS_VIOLATION",
                "raw": dict(raw),
            })
            continue

        if auth_id in seen_auth_ids:
            dedup_dropped += 1
            continue
        seen_auth_ids.add(auth_id)

        raw_dev = raw.get("device_id")
        device_id = str(raw_dev).strip() if raw_dev is not None and str(raw_dev).strip() else NO_DEVICE

        snap_raw = raw.get("feature_snapshot_json")
        if isinstance(snap_raw, Mapping):
            feature_snapshot = dict(snap_raw)
            snap_json = json.dumps(feature_snapshot, sort_keys=True, separators=(",", ":"))
        elif isinstance(snap_raw, str) and snap_raw.strip():
            feature_snapshot = json.loads(snap_raw)
            snap_json = snap_raw
        else:
            feature_snapshot = {}
            snap_json = "{}"

        schema_hash = str(raw.get("feature_schema_hash") or "")
        settled_dt = to_utc_datetime(raw.get("settled_at_utc")) or created_dt

        silver.append({
            "auth_id": auth_id,
            "stan": stan,
            "rrn": rrn,
            "card_id": card_id,
            "device_id": device_id,
            "amount_vnd": amount_vnd,
            "currency": currency,
            "channel": channel,
            "decision": str(raw.get("decision") or "approve").lower(),
            "score": float(raw["score"]) if raw.get("score") is not None else None,
            "model_version": raw.get("model_version"),
            "feature_schema_hash": schema_hash,
            "schema_hash_valid": schema_hash == FRAUD_MODEL_V1_SCHEMA_HASH,
            "feature_snapshot_json": snap_json,
            "feature_snapshot": feature_snapshot,
            "fallback": bool(raw.get("fallback", False)),
            "fallback_cause": raw.get("fallback_cause"),
            "fineract_posting_id": raw.get("fineract_posting_id"),
            "is_ecom": 1 if channel == "ecom" else 0,
            "is_foreign": 1 if currency != "VND" else 0,
            "is_night": 1 if 0 <= created_dt.hour < 6 else 0,
            "created_at_utc": created_dt.isoformat(),
            "settled_at_utc": settled_dt.isoformat(),
        })

    return silver, quarantined, dedup_dropped


def build_gold_fact_transactions(
    silver_records: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Project Silver records into Gold fact_transaction rows matching UC DDL."""
    facts: list[dict[str, Any]] = []
    for row in silver_records:
        facts.append({
            "auth_id": row["auth_id"],
            "stan": row["stan"],
            "rrn": row["rrn"],
            "card_id": row["card_id"],
            "amount_vnd": int(row["amount_vnd"]),
            "currency": row["currency"],
            "channel": row["channel"],
            "decision": row["decision"],
            "is_fraud": row.get("is_fraud"),
            "fineract_posting_id": row.get("fineract_posting_id"),
            "settled_at_utc": row.get("settled_at_utc") or row.get("created_at_utc"),
        })
    return facts


def merge_delayed_labels(
    fact_rows: Iterable[Mapping[str, Any]],
    delayed_labels: Iterable[Mapping[str, Any]],
    *,
    as_of_utc: datetime | str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Log-and-Wait merge: attach mature gold.delayed_labels onto gold.fact_transaction."""
    cutoff = to_utc_datetime(as_of_utc) if as_of_utc is not None else None
    mature_labels_by_auth: dict[str, dict[str, Any]] = {}
    immature_skipped = 0

    for lbl in delayed_labels:
        aid = str(lbl.get("auth_id") or "").strip()
        if not aid:
            continue
        mature_dt = to_utc_datetime(lbl.get("mature_at_utc"))
        if cutoff is not None and mature_dt is not None and mature_dt > cutoff:
            immature_skipped += 1
            continue

        reported_dt = to_utc_datetime(lbl.get("dispute_reported_at_utc"))
        existing = mature_labels_by_auth.get(aid)
        if existing is not None:
            prev_dt = to_utc_datetime(existing.get("dispute_reported_at_utc"))
            if prev_dt is not None and (reported_dt is None or reported_dt <= prev_dt):
                continue

        mature_labels_by_auth[aid] = {
            "is_fraud": int(lbl["is_fraud"]),
            "label_source": str(lbl.get("label_source") or "chargeback"),
            "dispute_reported_at_utc": reported_dt.isoformat() if reported_dt else None,
            "label_as_of": str(lbl.get("label_as_of") or ""),
        }

    merged: list[dict[str, Any]] = []
    labeled_count = 0
    fraud_positives = 0
    for row in fact_rows:
        out = dict(row)
        lbl = mature_labels_by_auth.get(str(out["auth_id"]))
        if lbl is not None:
            out["is_fraud"] = lbl["is_fraud"]
            out["label_source"] = lbl["label_source"]
            out["label_as_of"] = lbl["label_as_of"]
            labeled_count += 1
            if lbl["is_fraud"] == 1:
                fraud_positives += 1
        merged.append(out)

    return merged, {
        "labeled_count": labeled_count,
        "immature_labels_skipped": immature_skipped,
        "fraud_positives_count": fraud_positives,
    }


def run_medallion_etl(
    *,
    catalog: str,
    s3_bucket: str,
    bronze_records: Iterable[Mapping[str, Any]] = (),
    delayed_labels: Iterable[Mapping[str, Any]] = (),
    as_of_utc: datetime | str | None = None,
) -> tuple[dict[str, Any], MedallionETLReport]:
    """Execute Bronze -> Silver -> Gold + Log-and-Wait merge in-memory / locally."""
    bronze_list = list(bronze_records)
    silver, quarantined, dedup_dropped = normalize_bronze_to_silver(bronze_list)
    facts = build_gold_fact_transactions(silver)
    merged_facts, label_stats = merge_delayed_labels(
        facts, delayed_labels, as_of_utc=as_of_utc
    )

    report = MedallionETLReport(
        catalog=catalog,
        s3_bucket=s3_bucket,
        bronze_count=len(bronze_list),
        silver_count=len(silver),
        quarantined_count=len(quarantined),
        dedup_dropped_count=dedup_dropped,
        gold_fact_count=len(merged_facts),
        labeled_count=label_stats["labeled_count"],
        immature_labels_skipped=label_stats["immature_labels_skipped"],
        fraud_positives_count=label_stats["fraud_positives_count"],
    )
    artifacts = {
        "silver": silver,
        "quarantined": quarantined,
        "gold_fact_transaction": merged_facts,
        "report": asdict(report),
    }
    return artifacts, report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run VELURA Medallion ETL")
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--s3-bucket", required=True)
    parser.add_argument("--input-json", default=None)
    parser.add_argument("--labels-json", default=None)
    parser.add_argument("--as-of-utc", default=None)
    parser.add_argument("--output-json", default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    bronze_records: list[dict[str, Any]] = []
    delayed_labels: list[dict[str, Any]] = []

    if args.input_json:
        bronze_records = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
    if args.labels_json:
        delayed_labels = json.loads(Path(args.labels_json).read_text(encoding="utf-8"))

    artifacts, report = run_medallion_etl(
        catalog=args.catalog,
        s3_bucket=args.s3_bucket,
        bronze_records=bronze_records,
        delayed_labels=delayed_labels,
        as_of_utc=args.as_of_utc,
    )

    if args.output_json:
        out_path = Path(args.output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(artifacts, indent=2), encoding="utf-8")

    print(
        f"[velura-medallion-etl] catalog={report.catalog} s3_bucket=s3://{report.s3_bucket} "
        f"silver={report.silver_count} gold_fact={report.gold_fact_count} "
        f"labeled={report.labeled_count} quarantined={report.quarantined_count}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
