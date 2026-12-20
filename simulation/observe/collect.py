"""Publish only verified synthetic counters. Never serve the source reports."""

import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

STATE = Path.home() / ".local/state/velura-observe"
PUBLIC = STATE / "metrics.json"


def run(*args):
    return subprocess.check_output(args, text=True, timeout=25).strip()


def save(path, text):
    temp = path.with_suffix(".tmp")
    temp.write_text(text)
    temp.replace(path)


def epoch(value):
    return int(datetime.fromisoformat(value).timestamp())


def replay():
    r = json.loads(run("bash", "../gateway/ask.sh", "risk"))["risk"]
    if not re.fullmatch("replay-[0-9]+", r["job"]) or not re.fullmatch(
        "[a-f0-9]{64}", r["model_version"]
    ):
        raise ValueError("bad replay identity")
    status = json.loads(run("kubectl", "-n", "velura-sim", "get", "job", r["job"], "-o", "json"))[
        "status"
    ]
    d = r["decisions"]
    if status.get("succeeded") != 1 or sum(d.values()) != r["authorizations"]:
        raise ValueError("uncommitted replay")
    save(STATE / "champion", r["model_version"] + "\n")
    return {
        "ts": epoch(status["completionTime"]),
        "total": r["authorizations"],
        "approve": d["approve"],
        "step_up": d["step_up"],
        "decline": d["decline"],
        "alerts": r["takeover_alerts"],
    }


def batch():
    r = json.loads(Path("../batch/report.json").read_text())
    line = json.loads(Path("../batch/lineage.json").read_text())
    if line["eventType"] != "COMPLETE" or line["run"]["runId"] != r["runId"]:
        raise ValueError("unmatched batch")
    t = r["tables"]
    return {
        "ts": epoch(line["eventTime"]),
        "bronze": t["bronze.raw_transactions"],
        "silver": t["silver.stg_transactions"],
        "gold": t["gold.fact_transaction"],
        "tables": len(t),
        "checks": r["goldChecks"],
        "samples": r["sampleChecks"],
    }


def stream():
    log = run(
        "journalctl",
        "--user",
        "-u",
        "velura-phase@stream.service",
        "-g",
        '^\\{"app_events_consumed"',
        "-n",
        "1",
        "-o",
        "json",
        "--no-pager",
    )
    entry = json.loads(log)
    r = json.loads(entry["MESSAGE"])
    if (
        not r["restored_checkpoint"]
        or r["cross_restart_takeovers_alerted"] != r["cross_restart_takeovers"]
    ):
        raise ValueError("checkpoint mismatch")
    return {
        "ts": int(entry["__REALTIME_TIMESTAMP"]) // 1000000,
        "events": r["app_events_consumed"],
        "alerts": r["cep_alerts_consumed"],
        "mismatches": r["session_mismatches"],
        "recovered": r["cross_restart_takeovers_alerted"],
    }


def collect(key):
    if key == "shadow":
        report = Path("../training/report.json")
        r = json.loads(report.read_text())
        if (
            r["promoted"] is not False
            or r["champion"]["live_version"] != (STATE / "champion").read_text().strip()
            or not r["gates"]
            or not all(r["gates"].values())
        ):
            raise ValueError("shadow evaluation invalid")
        return {
            "ts": int(report.stat().st_mtime),
            "candidate": round(r["metrics"]["candidate"]["pr_auc"] * 10000),
            "champion": round(r["metrics"]["champion"]["pr_auc"] * 10000),
            "psi": round(max(r["input_psi_valid_to_test"].values()) * 10000),
            "features": len(r["features"]),
            "rows": r["counts"]["test"]["rows"],
            "frauds": r["counts"]["test"]["frauds"],
        }
    if key == "replay":
        return replay()
    name = "velura-bridge" if key == "bridge" else "velura-phase@" + key
    fields = dict(
        line.split("=", 1)
        for line in run(
            "systemctl",
            "--user",
            "show",
            name + ".service",
            "-p",
            "Result,ExecMainExitTimestamp,ActiveState",
        ).splitlines()
    )
    if fields["Result"] != "success" or fields["ActiveState"] != "inactive":
        raise ValueError("no completed service")
    ts = int(run("date", "-d", fields["ExecMainExitTimestamp"], "+%s"))
    data = {"batch": batch, "stream": stream}.get(key, lambda: {"ts": ts})()
    if not 0 <= ts - data["ts"] < 1200:
        raise ValueError("unmatched evidence")
    return data


def main():
    old = json.loads(PUBLIC.read_text()) if PUBLIC.exists() else {}
    out = {}
    for key in ("replay", "batch", "stream", "feast", "bridge", "shadow"):
        try:
            data = collect(key)
            if (
                not all(type(x) is int and x >= 0 for x in data.values())
                or not 0 < data["ts"] <= time.time() + 5
            ):
                raise ValueError("invalid counters")
            out[key] = dict(data, failed=False)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            print(key, type(exc).__name__)
            out[key] = dict(old[key], failed=True) if old.get(key) else None
    save(PUBLIC, json.dumps(out))


if __name__ == "__main__":
    main()
