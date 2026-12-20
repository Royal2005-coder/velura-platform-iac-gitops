"""Validate the actual upstream predictor using Kubeflow Pipelines local execution."""

from kfp import compiler, dsl, local


@dsl.component(install_kfp_package=False)
def convert() -> str:
    import hashlib
    import pathlib

    import xgboost

    booster = xgboost.Booster(model_file="/work/model.ubj")
    if booster.feature_names != ["amount_vnd", "is_ecom", "is_atm", "is_foreign", "is_night"]:
        raise ValueError("Unexpected champion features")
    booster.save_model("/work/model.json")
    return hashlib.sha256(pathlib.Path("/work/model.json").read_bytes()).hexdigest()


@dsl.component(install_kfp_package=False)
def validate(digest: str) -> str:
    import hashlib
    import json
    import subprocess
    import sys
    import time
    import urllib.error
    import urllib.request
    from pathlib import Path

    if hashlib.sha256(Path("/work/model.json").read_bytes()).hexdigest() != digest:
        raise ValueError("converted artifact mismatch")
    meta = json.loads(Path("/work/metadata.json").read_text())
    rows = json.loads(Path("/work/fixture.json").read_text())
    keys = ["amount_vnd", "is_ecom", "is_atm", "is_foreign", "is_night"]
    data = json.dumps(
        {"instances": [dict(zip(keys, row[:5], strict=True)) for row in rows]}
    ).encode()
    url = "http://127.0.0.1:8080/v1/models/card-fraud"
    proc = subprocess.Popen(
        [sys.executable, "/app/predictor.py", "--model_name", "card-fraud", "--workers", "1"]
    )
    try:
        for _ in range(100):
            if proc.poll() is not None:
                raise RuntimeError("predictor exited")
            try:
                with urllib.request.urlopen(url, timeout=2) as response:
                    if json.load(response)["ready"]:
                        break
            except urllib.error.URLError:
                pass
            time.sleep(0.3)
        request = urllib.request.Request(
            url + ":predict", data, {"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.load(response)
        if result["model_version"] != meta["version"] or any(
            result[k] != meta[k] for k in ["t_low", "t_high"]
        ):
            raise ValueError("version or threshold mismatch")
        errors = []
        for row, score in zip(rows, result["predictions"], strict=True):
            decision = (
                "decline"
                if score >= meta["t_high"]
                else "step_up"
                if score >= meta["t_low"]
                else "approve"
            )
            if decision != row[-1] or not abs(score - row[-2]) <= 1e-6:
                raise ValueError("parity failure")
            errors.append(abs(score - row[-2]))
        report = json.dumps(
            {
                "rows": len(rows),
                "max_error": max(errors),
                "ubj": meta["version"],
                "converted": digest,
            }
        )
        print(report)
        return report
    finally:
        proc.terminate()
        proc.wait(timeout=15)


@dsl.pipeline(name="velura-champion-parity")
def pipeline() -> str:
    return validate(digest=convert().output).output


compiler.Compiler().compile(pipeline, "/work/parity.yaml")
local.init(runner=local.SubprocessRunner(use_venv=False), pipeline_root="/work/results")
print("KFP_PARITY", pipeline().output)
