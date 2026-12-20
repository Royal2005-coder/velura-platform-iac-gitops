"""Probe the local scheduler; submit and observe a unique run under the host lock."""

import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

conn = sqlite3.connect("file:/tables/airflow/airflow.db?mode=ro", uri=True, timeout=3)
ready = conn.execute("""SELECT EXISTS (SELECT 1 FROM job WHERE job_type='SchedulerJob'
    AND state='running' AND latest_heartbeat > datetime('now','-180 seconds'))
    AND EXISTS (SELECT 1 FROM dag WHERE dag_id='velura_medallion' AND is_active AND NOT is_paused)""").fetchone()[
    0
]
if not ready:
    sys.exit(1)
if sys.argv[1:] == ["trigger"]:
    run = "manual__" + str(uuid4())
    subprocess.run(["airflow", "dags", "trigger", "-r", run, "velura_medallion"], check=True)
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        state = conn.execute(
            "SELECT state FROM dag_run WHERE dag_id='velura_medallion' AND run_id=?", (run,)
        ).fetchone()[0]
        if state == "success":
            print(run, state)
            break
        if state == "failed":
            raise RuntimeError(f"Airflow run failed: {run}")
        time.sleep(5)
    else:
        raise TimeoutError(run)
