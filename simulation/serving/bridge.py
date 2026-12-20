"""Publish only reconciled synthetic run aggregates from the private journal."""

import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = "/Volumes/velura_dev/ml/replay_evidence/v2"
EXP = "2566396904888327"
STATE = Path.home() / ".local/state/velura-bridge"
QUERY = """
select json_build_object('job',r.job,'cycle',r.cycle,'day',r.day,'report',report,
 'approve',count(*) filter(where decision='approve'), 'decline',count(*) filter(where decision='decline'),
 'step_up',count(*) filter(where decision='step_up'), 'alerts',(select count(*) from alerts a where a.job=r.job),
 'consistent',bool_and(d.cycle=r.cycle and d.version=report#>>'{model,model_version}' and decision=case
 when score >= (report#>>'{model,t_high}')::float8 then 'decline' when score >= (report#>>'{model,t_low}')::float8 then 'step_up' else 'approve' end),
 'digest',(select encode(sha256(payload),'hex') from models where version=report#>>'{model,model_version}'))
 from runs r left join decisions d using(job) group by r.job order by r.cycle desc,r.day desc
"""


def sql(query):
    return subprocess.check_output(
        [
            "kubectl",
            "-n",
            "velura-sim",
            "exec",
            "deploy/pg",
            "--",
            "psql",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "replay",
            "-d",
            "simulation",
            "-c",
            f"begin read only; {query}; commit",
        ],
        text=True,
        timeout=45,
    ).splitlines()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def project(row):
    r = row["report"]
    model = r["model"]
    job = row["job"]
    check(
        re.fullmatch("replay-[a-z0-9-]{1,55}", job)
        and row["consistent"]
        and row["digest"] == model["model_version"],
        "identity",
    )
    check(
        (row["cycle"], row["day"]) == (r["cycle"], r["day"]) and row["alerts"] == r["takeovers"],
        "journal",
    )
    counts = {k: row[k] for k in ("approve", "step_up", "decline")}
    check(
        all(r["decisions"].get(k, 0) == v for k, v in counts.items())
        and sum(counts.values()) == r["authorizations"] == r["stream_auth"] == model["scored_rows"]
        and r["app_events"] == r["stream_app"],
        "counts",
    )
    metrics = dict(
        counts,
        alerts=row["alerts"],
        **{k: r[k] for k in ("late", "app_events", "authorizations", "stream_auth", "stream_app")},
    )
    check(all(type(v) is int and 0 <= v <= 1000000 for v in metrics.values()), "counter")
    metrics.update(
        t_low=model["t_low"],
        t_high=model["t_high"],
        max_psi=max(model["psi"].values()),
        stress_max_psi=max(model["stress_psi"].values()),
    )
    if model["pr_auc"] is not None:
        metrics["pr_auc"] = model["pr_auc"]
    check(
        all(type(v) in (int, float) and math.isfinite(v) for v in metrics.values())
        and 0 <= metrics["t_low"] <= metrics["t_high"] <= 1,
        "metrics",
    )
    return dict(job=job, day=row["day"], cycle=row["cycle"], model_digest=row["digest"], **metrics)


def db(*args):
    return subprocess.check_output(["databricks", *args, "-p", "velura", "-o", "json"], timeout=90)


def api(path, body, method="post"):
    return json.loads(db("api", method, "/api/2.0/" + path, "--json", json.dumps(body)) or "{}")


def track(item, digest):
    base = "mlflow/runs/"
    job = item["job"]
    stamp = int(time.time() * 1000)
    found = api(
        base + "search",
        {"experiment_ids": [EXP], "filter": f"tags.velura_job = '{job}'", "max_results": 2},
    ).get("runs", [])
    check(len(found) <= 1, "duplicate MLflow runs")
    tags = {
        "velura_job": job,
        "evidence_sha256": digest,
        "champion": item["model_digest"],
        "simulation_day": item["day"],
    }
    run = (
        found[0]
        if found
        else api(
            base + "create",
            {
                "experiment_id": EXP,
                "start_time": stamp,
                "tags": [{"key": k, "value": v} for k, v in tags.items()],
            },
        )["run"]
    )
    check(
        tags.items() <= {t["key"]: t["value"] for t in run["data"]["tags"]}.items(),
        "MLflow tag conflict",
    )
    rid = run["info"]["run_id"]
    expected = {k: v for k, v in item.items() if isinstance(v, (int, float))}

    def verify(run):
        actual = {m["key"]: m["value"] for m in run["data"]["metrics"]}
        check(
            all(math.isclose(v, actual[k], abs_tol=1e-10) for k, v in expected.items()),
            "metric conflict",
        )

    if run["info"]["status"] == "RUNNING":
        if not run["data"].get("metrics"):
            api(
                base + "log-batch",
                {
                    "run_id": rid,
                    "metrics": [
                        {"key": k, "value": v, "timestamp": stamp, "step": 0}
                        for k, v in expected.items()
                    ],
                },
            )
        else:
            verify(run)
        api(
            base + "update",
            {"run_id": rid, "status": "FINISHED", "end_time": int(time.time() * 1000)},
        )
        run = api(base + "get", {"run_id": rid}, "get")["run"]
    check(run["info"]["status"] == "FINISHED", "run state")
    verify(run)
    return rid


def publish(item, existing):
    payload = canonical(item)
    job = item["job"]
    name = job + ".json"
    digest = hashlib.sha256(payload).hexdigest()
    check(len(payload) < 4096, "payload size")
    ack = STATE / job
    if ack.exists():
        check(ack.read_text().split()[0] == digest, "local digest conflict")
        if name in existing:
            return False
    remote = "dbfs:" + ROOT + "/" + name
    with tempfile.TemporaryDirectory() as folder:
        src = Path(folder) / name
        src.write_bytes(payload)
        if name not in existing:
            db("fs", "cp", str(src), remote)
        dst = Path(folder) / "check"
        db("fs", "cp", remote, str(dst))
        check(dst.read_bytes() == payload, "immutable UC conflict")
    rid = track(item, digest)
    tmp = STATE / (job + ".tmp")
    tmp.write_text(f"{digest} {rid}\n")
    tmp.replace(ack)
    print("verified", job, rid, flush=True)
    return True


def execute(statement):
    result = api(
        "sql/statements",
        {"warehouse_id": "1a6fe4ef198d87c8", "statement": statement, "wait_timeout": "30s"},
    )
    for _ in range(40):
        if result["status"]["state"] not in ("PENDING", "RUNNING"):
            break
        time.sleep(3)
        result = api("sql/statements/" + result["statement_id"], {}, "get")
    check(result["status"]["state"] == "SUCCEEDED", str(result["status"]))
    return result


def reconcile(items):
    table = "velura_dev.ml.velura_sim_replay_v2"
    fields = "job STRING, cycle INT, day STRING, authorizations INT, approve INT, step_up INT, decline INT, model_digest STRING, alerts INT, late INT, app_events INT, stream_auth INT, stream_app INT, t_low DOUBLE, t_high DOUBLE, max_psi DOUBLE, stress_max_psi DOUBLE, pr_auc DOUBLE"
    hashes = ",".join("'" + hashlib.sha256(canonical(i)).hexdigest() + "'" for i in items)
    source = f"""SELECT data.*, sha2(value,256) AS evidence_hash
      FROM (SELECT value,from_json(value,'{fields}') AS data
      FROM read_files('{ROOT}/*.json',format=>'text')) WHERE sha2(value,256) IN ({hashes})"""
    execute(f"CREATE TABLE IF NOT EXISTS {table} ({fields}, evidence_hash STRING) USING DELTA")
    execute(f"""MERGE INTO {table} t USING (SELECT DISTINCT * FROM ({source})) s
      ON t.job=s.job OR (t.cycle=s.cycle AND t.day=s.day)
      WHEN NOT MATCHED THEN INSERT *""")
    result = execute(f"""SELECT t.job,t.cycle,t.day,t.authorizations,t.approve,t.step_up,t.decline,t.model_digest,t.evidence_hash
      FROM {table} t JOIN ({source}) s ON t.job=s.job AND t.evidence_hash=s.evidence_hash""")
    rows = result["result"]["data_array"]
    data = {row[0]: row[1:] for row in rows}
    check(
        len(data) == len(rows) and not result["manifest"].get("truncated"),
        "SQL duplicate or truncated",
    )
    for item in items:
        check(
            data[item["job"]]
            == [
                str(item[k])
                for k in (
                    "cycle",
                    "day",
                    "authorizations",
                    "approve",
                    "step_up",
                    "decline",
                    "model_digest",
                )
            ]
            + [hashlib.sha256(canonical(item)).hexdigest()],
            "SQL mismatch",
        )
    event = {
        "eventType": "COMPLETE",
        "eventTime": datetime.now(UTC).isoformat(),
        "run": {"runId": result["statement_id"]},
        "job": {"namespace": "velura.sim", "name": "merge-and-reconcile"},
        "producer": "https://github.com/cvinhnguyen/card-fraud-platform",
        "schemaURL": "https://openlineage.io/spec/1-0-5/OpenLineage.json#/definitions/RunEvent",
        "inputs": [{"namespace": "databricks://velura_dev", "name": ROOT}],
        "outputs": [{"namespace": "databricks://velura_dev", "name": table}],
    }
    tmp = STATE / "lineage.tmp"
    tmp.write_bytes(canonical(event))
    tmp.replace(STATE / "lineage.json")
    print(
        "SQL verified", result["statement_id"], len(items), sum(i["authorizations"] for i in items)
    )


if __name__ == "__main__":
    os.umask(0o077)
    STATE.mkdir(parents=True, exist_ok=True)
    lock = (STATE / ".lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    rows = list(map(json.loads, sql(QUERY)))
    check(rows, "empty journal")
    if sys.argv[1:] == ["sql"]:
        reconcile(list(map(project, rows)))
    else:
        db("fs", "mkdir", "dbfs:" + ROOT)
        existing = {
            entry["name"]
            for entry in json.loads(db("fs", "ls", "dbfs:" + ROOT) or "[]")
            if not entry["is_directory"]
        }
        errors = 0
        updates = 0
        for row in rows:
            try:
                updates += publish(project(row), existing)
            except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
                print("failed", row["job"], type(exc).__name__, str(exc)[:160], file=sys.stderr)
                errors += 1
                if errors >= 3 and isinstance(exc, subprocess.SubprocessError):
                    break
        print("retained", len(rows), "updated", updates, "errors", errors)
        sys.exit(bool(errors))
