"""VELURA T+1 Fineract vs Decision Journal vs Delta Lake Reconciliation task."""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ReconciliationResult:
    catalog: str
    status: str
    checked_count: int
    unmatched_fineract: list[str]
    unmatched_journal: list[str]
    unmatched_delta: list[str]
    field_mismatches: list[dict[str, Any]]
    duplicate_fineract_auth_ids: list[str]
    variance_count: int

    @property
    def ok(self) -> bool:
        return self.variance_count == 0


def _normalize_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    auth_id = str(raw.get("external_id") or raw["auth_id"])
    return {
        "auth_id": auth_id,
        "stan": str(raw["stan"]),
        "rrn": str(raw["rrn"]),
        "amount_vnd": int(raw["amount_vnd"]),
        "currency": str(raw["currency"]).upper(),
    }


def reconcile_t1(
    *,
    catalog: str,
    fineract_postings: Iterable[Mapping[str, Any]],
    journal_records: Iterable[Mapping[str, Any]],
    delta_fact_transactions: Iterable[Mapping[str, Any]],
) -> ReconciliationResult:
    """Compare Fineract postings, Postgres decision_journal, and Delta gold.fact_transaction."""
    fin_by_auth: dict[str, dict[str, Any]] = {}
    dup_fin: list[str] = []
    for raw in fineract_postings:
        row = _normalize_row(raw)
        aid = row["auth_id"]
        if aid in fin_by_auth:
            dup_fin.append(aid)
        fin_by_auth[aid] = row

    jrn_by_auth: dict[str, dict[str, Any]] = {}
    for raw in journal_records:
        row = _normalize_row(raw)
        jrn_by_auth[row["auth_id"]] = row

    dlt_by_auth: dict[str, dict[str, Any]] = {}
    for raw in delta_fact_transactions:
        row = _normalize_row(raw)
        dlt_by_auth[row["auth_id"]] = row

    all_ids = sorted(set(fin_by_auth) | set(jrn_by_auth) | set(dlt_by_auth))
    unmatched_fin: list[str] = []
    unmatched_jrn: list[str] = []
    unmatched_dlt: list[str] = []
    mismatches: list[dict[str, Any]] = []

    for aid in all_ids:
        f_row = fin_by_auth.get(aid)
        j_row = jrn_by_auth.get(aid)
        d_row = dlt_by_auth.get(aid)
        if f_row is None:
            unmatched_fin.append(aid)
        if j_row is None:
            unmatched_jrn.append(aid)
        if d_row is None:
            unmatched_dlt.append(aid)
        if f_row and j_row and d_row:
            for field in ("stan", "rrn", "amount_vnd", "currency"):
                if not (f_row[field] == j_row[field] == d_row[field]):
                    mismatches.append({
                        "auth_id": aid,
                        "field": field,
                        "fineract": f_row[field],
                        "journal": j_row[field],
                        "delta": d_row[field],
                    })

    unique_dups = sorted(set(dup_fin))
    variance_count = (
        len(unmatched_fin)
        + len(unmatched_jrn)
        + len(unmatched_dlt)
        + len(mismatches)
        + len(unique_dups)
    )
    return ReconciliationResult(
        catalog=catalog,
        status="PASS" if variance_count == 0 else "FAIL",
        checked_count=len(all_ids),
        unmatched_fineract=unmatched_fin,
        unmatched_journal=unmatched_jrn,
        unmatched_delta=unmatched_dlt,
        field_mismatches=mismatches,
        duplicate_fineract_auth_ids=unique_dups,
        variance_count=variance_count,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run VELURA T+1 Reconciliation")
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--fineract-json", default=None)
    parser.add_argument("--journal-json", default=None)
    parser.add_argument("--delta-json", default=None)
    parser.add_argument("--output-json", default=None)
    parser.add_argument("--fail-on-variance", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    fineract_rows = (
        json.loads(Path(args.fineract_json).read_text(encoding="utf-8"))
        if args.fineract_json
        else []
    )
    journal_rows = (
        json.loads(Path(args.journal_json).read_text(encoding="utf-8"))
        if args.journal_json
        else []
    )
    delta_rows = (
        json.loads(Path(args.delta_json).read_text(encoding="utf-8"))
        if args.delta_json
        else []
    )

    result = reconcile_t1(
        catalog=args.catalog,
        fineract_postings=fineract_rows,
        journal_records=journal_rows,
        delta_fact_transactions=delta_rows,
    )
    if args.output_json:
        out_path = Path(args.output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(asdict(result), indent=2), encoding="utf-8")

    print(
        f"[velura-t1-reconciliation] catalog={result.catalog} status={result.status} "
        f"checked={result.checked_count} variance={result.variance_count}"
    )
    if args.fail_on_variance and not result.ok:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
