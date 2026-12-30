#!/usr/bin/env python3
"""Validate alert rule files owned by the data-platform GitOps repository.

Usage: python3 scripts/alert-rules/check.py [file ...]
Defaults to observability/alert-rules/*.yaml. Exits 1 on any validation error.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

DURATION_RE = re.compile(r"^(\d+(ms|s|m|h|d|w|y))+$")
VALID_SEVERITIES = {"warning", "critical", "info"}
REQUIRED_DP_ALERTS = {
    "DataPlatformJobFailed": "warning",
    "DataPlatformCronJobStale": "critical",
    "DataPlatformWorkloadUnavailable": "critical",
    "DataPlatformWeeklyJobStale": "warning",
}


def _balanced(expr: str) -> bool:
    pairs = {"(": ")", "{": "}", "[": "]"}
    stack: list[str] = []
    quote: str | None = None
    for ch in expr:
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch in pairs:
            stack.append(pairs[ch])
        elif ch in pairs.values():
            if not stack or stack.pop() != ch:
                return False
    return not stack and quote is None


def check_files(paths: list[Path]) -> list[str]:
    errors: list[str] = []
    seen_alerts: dict[str, str] = {}
    for path in paths:
        if not path.exists():
            errors.append(f"{path}: file not found")
            continue
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{path}: invalid YAML: {exc}")
            continue
        if not isinstance(doc, dict) or not isinstance(doc.get("groups"), list) or not doc["groups"]:
            errors.append(f"{path}: expected a non-empty 'groups' list")
            continue
        for group in doc["groups"]:
            gname = group.get("name")
            rules = group.get("rules")
            if not gname:
                errors.append(f"{path}: group without a name")
                continue
            if not isinstance(rules, list) or not rules:
                errors.append(f"{path}: group {gname!r} has no rules")
                continue
            if "interval" in group and not DURATION_RE.match(str(group["interval"])):
                errors.append(f"{path}: group {gname!r} invalid interval {group['interval']!r}")
            for rule in rules:
                alert = rule.get("alert")
                if not alert:
                    errors.append(f"{path}: rule in group {gname!r} missing 'alert'")
                    continue
                if alert in seen_alerts:
                    errors.append(f"{path}: duplicate alert {alert!r} (also in {seen_alerts[alert]})")
                seen_alerts[alert] = str(path)
                expr = rule.get("expr")
                if not isinstance(expr, str) or not expr.strip():
                    errors.append(f"{path}: {alert}: empty expr")
                elif not _balanced(expr):
                    errors.append(f"{path}: {alert}: unbalanced quotes/brackets in expr")
                if not rule.get("for"):
                    errors.append(f"{path}: {alert}: missing 'for' duration")
                elif not DURATION_RE.match(str(rule["for"])):
                    errors.append(f"{path}: {alert}: invalid 'for' {rule['for']!r}")
                sev = (rule.get("labels") or {}).get("severity")
                if sev not in VALID_SEVERITIES:
                    errors.append(f"{path}: {alert}: severity must be one of {sorted(VALID_SEVERITIES)}")
                ann = rule.get("annotations") or {}
                for key in ("summary", "description"):
                    if not ann.get(key):
                        errors.append(f"{path}: {alert}: missing annotation {key!r}")
    for alert, sev in REQUIRED_DP_ALERTS.items():
        if alert not in seen_alerts:
            errors.append(f"required data-platform alert missing: {alert}")
    return errors


def main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parent.parent.parent
    paths = [Path(a) for a in argv[1:]] or [
        p
        for p in sorted((root / "observability" / "alert-rules").glob("*.yaml"))
        # kustomization.yaml renders the ConfigMap and is not a rule file.
        if p.name != "kustomization.yaml"
    ]
    if not paths:
        print("ERROR no alert rule files found")
        return 1
    errors = check_files(paths)
    if errors:
        for err in errors:
            print(f"ERROR {err}")
        print(f"alert rules: {len(errors)} error(s)")
        return 1
    alerts = sum(
        len(g.get("rules", []))
        for p in paths
        for g in yaml.safe_load(p.read_text(encoding="utf-8"))["groups"]
    )
    print(f"alert rules OK: {len(paths)} file(s), {alerts} rule(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
