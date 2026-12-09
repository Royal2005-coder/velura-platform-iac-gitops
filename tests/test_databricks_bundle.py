"""Databricks Asset Bundle validation and AI/BI Executive Dashboard tests."""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_DIR = REPO_ROOT / "databricks"

DEGRADATION_GROUPS = {
    "DATA_DRIFT_COVARIATE",
    "CONCEPT_DRIFT",
    "LABEL_DRIFT_PREVALENCE",
    "DATA_QUALITY_DLQ_PIPELINE",
    "TRAINING_SERVING_SKEW",
    "CALIBRATION_DRIFT",
    "LATENCY_INFRA_DEGRADATION",
    "SUBGROUP_FAIRNESS_REGRESSION",
}


class _MockDatabricksHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if "/Me" in self.path:
            self.wfile.write(
                json.dumps(
                    {
                        "id": "1001",
                        "userName": "velura-ci@velura.bank",
                        "displayName": "Velura CI",
                    }
                ).encode("utf-8")
            )
        elif "/workspace/get-status" in self.path:
            self.wfile.write(
                json.dumps(
                    {
                        "object_type": "DIRECTORY",
                        "object_id": 1,
                        "path": "/Workspace/Velura",
                    }
                ).encode("utf-8")
            )
        else:
            self.wfile.write(b"{}")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        if length:
            self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.mark.parametrize("target", ["velura_dev", "velura_stg", "velura_prod"])
def test_databricks_bundle_validate_all_targets(target: str) -> None:
    env = dict(os.environ)
    local_bin = str(Path.home() / ".local" / "bin")
    env["PATH"] = f"{local_bin}:{env.get('PATH', '')}"
    db_cli = shutil.which("databricks", path=env["PATH"])
    assert db_cli is not None, "databricks CLI must be installed via scripts/install_tools.sh"

    srv = http.server.HTTPServer(("127.0.0.1", 0), _MockDatabricksHandler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        env["DATABRICKS_HOST"] = f"http://127.0.0.1:{srv.server_port}"
        env["DATABRICKS_TOKEN"] = "dapi-velura-local-ci"
        env["DATABRICKS_CONFIG_FILE"] = os.devnull
        env["NO_PROXY"] = "127.0.0.1,localhost"
        env["no_proxy"] = "127.0.0.1,localhost"
        # Isolate local mock server from host profiles and proxy env vars
        for var in (
            "DATABRICKS_CONFIG_PROFILE",
            "DATABRICKS_CLIENT_ID",
            "DATABRICKS_CLIENT_SECRET",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "http_proxy",
            "https_proxy",
        ):
            env.pop(var, None)

        proc = subprocess.run(
            [db_cli, "bundle", "validate", "-t", target],
            cwd=DB_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, (
            f"databricks bundle validate failed for {target}:\n{proc.stdout}\n{proc.stderr}"
        )
        assert "Validation OK!" in proc.stdout
    finally:
        srv.shutdown()
        srv.server_close()


def test_databricks_cost_guardrails_and_unity_catalog_resources() -> None:
    bundle = yaml.safe_load((DB_DIR / "databricks.yml").read_text(encoding="utf-8"))
    assert set(bundle["targets"].keys()) == {"velura_dev", "velura_stg", "velura_prod"}

    uc = yaml.safe_load((DB_DIR / "resources" / "unity_catalog.yml").read_text(encoding="utf-8"))
    assert set(uc["resources"]["schemas"].keys()) == {"bronze", "silver", "gold", "ml", "governance"}
    assert len(uc["resources"]["registered_models"]) == 6

    pol = yaml.safe_load((DB_DIR / "resources" / "cluster_policies.yml").read_text(encoding="utf-8"))
    defn = json.loads(pol["resources"]["cluster_policies"]["velura_cost_guardrail"]["definition"])
    assert defn["autotermination_minutes"]["maxValue"] <= 15
    assert defn["autoscale.max_workers"]["maxValue"] <= 4
    assert defn["aws_attributes.availability"]["value"] == "SPOT_WITH_FALLBACK"

    jobs = yaml.safe_load((DB_DIR / "resources" / "lakeflow_jobs.yml").read_text(encoding="utf-8"))
    for job_name, job_cfg in jobs["resources"]["jobs"].items():
        for jc in job_cfg.get("job_clusters", []):
            nc = jc["new_cluster"]
            assert nc["policy_id"] == "${resources.cluster_policies.velura_cost_guardrail.id}", (
                f"{job_name} job_cluster missing velura_cost_guardrail policy_id"
            )
            assert nc["autoscale"]["max_workers"] <= 4, f"{job_name} exceeds max_workers<=4"
            assert nc["aws_attributes"]["availability"] == "SPOT_WITH_FALLBACK"
            assert nc.get("spark_conf", {}).get("spark.databricks.cluster.profile") != "singleNode"

    sql_ddl = (DB_DIR / "src" / "sql" / "01_bootstrap_uc_tables.sql").read_text(encoding="utf-8")
    assert "decision_journal" in sql_ddl
    assert "delayed_labels" in sql_ddl
    assert "model_degradation_events" in sql_ddl


def test_aibi_executive_dashboard_lvdash_json_contract() -> None:
    dash_path = DB_DIR / "src" / "dashboards" / "velura_executive_health.lvdash.json"
    data = json.loads(dash_path.read_text(encoding="utf-8"))

    assert "datasets" in data and len(data["datasets"]) >= 2
    assert "pages" in data and len(data["pages"]) >= 1
    assert "uiSettings" in data and "theme" in data["uiSettings"]

    # Ensure bare table names only in queryLines (no catalog.schema prefix)
    sql_all = "\n".join(
        "".join(ds["queryLines"]) for ds in data["datasets"]
    )
    assert "velura_dev." not in sql_all
    assert "velura_prod." not in sql_all
    for group in DEGRADATION_GROUPS:
        assert group in sql_all, f"Missing degradation group {group} in AI/BI dashboard"

    # Validate page layout & widget fieldName bindings
    page = data["pages"][0]
    assert page["pageType"] == "PAGE_TYPE_CANVAS"
    assert page["layoutVersion"] == "GRID_V1"

    for item in page["layout"]:
        pos = item["position"]
        assert 0 <= pos["x"] < 12
        assert pos["x"] + pos["width"] <= 12
        w = item["widget"]
        if "spec" not in w:
            continue
        spec = w["spec"]
        wtype = spec["widgetType"]
        expected_v = 2 if wtype in {"counter", "table"} else 3
        assert spec["version"] == expected_v, f"Widget {w['name']} ({wtype}) has wrong version"

        query_field_names = {
            f["name"] for q in w["queries"] for f in q["query"]["fields"]
        }
        encodings = spec["encodings"]
        if wtype == "counter":
            assert encodings["value"]["fieldName"] in query_field_names
        elif wtype == "table":
            for col in encodings["columns"]:
                assert col["fieldName"] in query_field_names
        else:
            for axis in ("x", "y", "color"):
                if axis in encodings and "fieldName" in encodings[axis]:
                    assert encodings[axis]["fieldName"] in query_field_names

    # Ensure severity mapping aligns with M3 degradation_matrix.py ("CRITICAL", "WARNING", "INFO")
    bar_widget = next(
        item["widget"]
        for item in page["layout"]
        if item["widget"].get("name") == "bar-degradation-taxonomy"
    )
    mappings = {
        m["value"]: m["color"]
        for m in bar_widget["spec"]["encodings"]["color"]["scale"]["mappings"]
    }
    assert set(mappings.keys()) == {"CRITICAL", "WARNING", "INFO"}
