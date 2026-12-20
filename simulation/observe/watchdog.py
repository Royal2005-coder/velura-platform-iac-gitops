#!/usr/bin/env python3
"""Continuity watchdog for the BankOps simulation loop.

Reads published aggregate metrics and local unit state, records issues to
~/.local/state/velura-observe/watchdog.json and the journal. Never mutates
simulation data, never resumes replay, never promotes a model.
"""

from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

STATE = Path.home() / ".local/state/velura-observe"
METRICS = STATE / "metrics.json"
OUT = STATE / "watchdog.json"

# key -> (max age seconds, human cadence)
MAX_AGE = {
    "replay": (70 * 60, "hourly :07"),
    "feast": (70 * 60, "hourly :18"),
    "bridge": (8 * 3600, "6-hourly :13"),
    "batch": (30 * 3600, "daily 02:22"),
    "stream": (30 * 3600, "daily 04:22"),
    "shadow": (8 * 3600, "6-hourly :25"),
}

SAFE_UNITS = (
    "velura-observe.service",
    "velura-collect.timer",
    "velura-aws-mock.service",
    "bankops-tunnel.service",
)


def run(*args: str, timeout: int = 25) -> str:
    try:
        return subprocess.check_output(args, text=True, timeout=25).strip()
    except Exception as exc:  # noqa: BLE001
        return f"__error__:{exc}"


def systemctl(*args: str) -> str:
    return run("systemctl", "--user", *args)


def check_metrics(now: int) -> list[str]:
    issues: list[str] = []
    try:
        data = json.loads(METRICS.read_text())
    except Exception as exc:  # noqa: BLE001
        return [f"metrics_unreadable: {exc}"]
    for key, (limit, cadence) in MAX_AGE.items():
        item = data.get(key) or {}
        ts = int(item.get("ts") or 0)
        age = now - ts if ts else None
        if age is None or age > limit:
            issues.append(f"stale:{key} age={age}s limit={limit}s cadence={cadence}")
    return issues


def check_units() -> list[str]:
    issues: list[str] = []
    for unit in SAFE_UNITS:
        state = systemctl("is-active", unit)
        if state != "active":
            systemctl("start", unit)
            after = systemctl("is-active", unit)
            issues.append(f"unit_restarted:{unit} {state}->{after}")
    failed = systemctl("list-units", "--failed", "--no-legend", "--plain", "--state=failed")
    for line in failed.splitlines():
        name = line.split()[0] if line.split() else ""
        if name.startswith("velura-"):
            issues.append(f"unit_failed:{name}")
    return issues


def check_cluster() -> list[str]:
    issues: list[str] = []
    # kubectl prints harmless k3s config.yaml.d warnings to stderr; keep stdout only
    replay = run("kubectl", "-n", "velura-sim", "get", "cronjob", "replay", "-o", "jsonpath={.spec.suspend}")
    if replay == "true":
        issues.append("replay_cronjob_suspended")
    elif replay.startswith("__error__"):
        issues.append("kubectl_unavailable")
    nodes = run("kubectl", "get", "nodes", "-o", "json")
    try:
        for node in json.loads(nodes).get("items", []):
            name = node["metadata"]["name"]
            for cond in node.get("status", {}).get("conditions", []):
                if cond.get("type") in ("MemoryPressure", "DiskPressure") and cond.get("status") == "True":
                    issues.append(f"node_{cond['type'].lower()}:{name}")
    except Exception:  # noqa: BLE001
        pass
    vault = run("kubectl", "-n", "velura-vault", "exec", "vault-0", "--", "vault", "status", "-format=json")
    try:
        if json.loads(vault).get("sealed"):
            issues.append("vault_sealed")
    except Exception:  # noqa: BLE001
        pass
    return issues


def main() -> int:
    now = int(time.time())
    issues = check_metrics(now) + check_units() + check_cluster()
    state = {
        "ts": now,
        "iso": datetime.now(timezone.utc).isoformat(),
        "ok": not issues,
        "issues": issues,
    }
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    tmp.replace(OUT)
    print(json.dumps(state))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
