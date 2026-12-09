"""Terraform IaC validation tests (real terraform validate + cost/emulator-compat guardrails)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from velura_aws_mock import EmulatorConfig, VeluraAwsMockServer

REPO_ROOT = Path(__file__).resolve().parent.parent
TF_DIR = REPO_ROOT / "terraform"


def _tool_env() -> dict[str, str]:
    env = dict(os.environ)
    local_bin = str(Path.home() / ".local" / "bin")
    env["PATH"] = f"{local_bin}:{env.get('PATH', '')}"
    return env


def test_terraform_validate_passes() -> None:
    env = _tool_env()
    tf = shutil.which("terraform", path=env["PATH"])
    assert tf is not None, "terraform must be installed via scripts/install_tools.sh"

    if not (TF_DIR / ".terraform").exists():
        init_proc = subprocess.run(
            [tf, "init", "-backend=false", "-no-color"],
            cwd=TF_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert init_proc.returncode == 0, f"terraform init failed:\n{init_proc.stderr}"

    val_proc = subprocess.run(
        [tf, "validate", "-no-color"],
        cwd=TF_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert val_proc.returncode == 0, f"terraform validate failed:\n{val_proc.stdout}\n{val_proc.stderr}"
    assert "Success! The configuration is valid." in val_proc.stdout


def test_terraform_s3_gateway_endpoint_cost_guardrails_and_emulator_compat() -> None:
    vpc_tf = (TF_DIR / "modules" / "vpc" / "main.tf").read_text(encoding="utf-8")
    kms_tf = (TF_DIR / "modules" / "kms" / "main.tf").read_text(encoding="utf-8")
    iam_tf = (TF_DIR / "modules" / "iam" / "main.tf").read_text(encoding="utf-8")

    # S3 Gateway Endpoint attached to private route tables
    assert 'resource "aws_vpc_endpoint" "s3_gateway"' in vpc_tf
    assert 'vpc_endpoint_type = "Gateway"' in vpc_tf
    assert "aws_route_table.private[*].id" in vpc_tf

    # NAT Gateway cost guardrail toggles
    assert "var.enable_nat_gateway" in vpc_tf
    assert "var.single_nat_gateway" in vpc_tf

    # aws-emulator 501 stub compatibility (ec2:CreateSubnet and kms:TagResource)
    assert "var.enable_emulator_compat ? 0 : length(var.private_subnet_cidrs)" in vpc_tf
    assert "var.enable_emulator_compat ? null :" in kms_tf

    # Cross-Account IAM trust for Databricks Unity Catalog
    assert "sts:AssumeRole" in iam_tf
    assert "sts:ExternalId" in iam_tf

    # Environments
    for env_name in ("dev", "stg", "prod", "emulator"):
        tfvars = TF_DIR / "envs" / env_name / "terraform.tfvars"
        assert tfvars.exists(), f"Missing {tfvars}"
        text = tfvars.read_text(encoding="utf-8")
        assert "single_nat_gateway" in text
        if env_name == "emulator":
            assert "enable_emulator_compat = true" in text
            assert "enable_nat_gateway     = false" in text
            assert "https://127.0.0.1:9297" in text
        elif env_name == "dev":
            assert "enable_nat_gateway     = false" in text


def test_terraform_apply_emulator_compat_against_501_stub_server(tmp_path: Path) -> None:
    env = _tool_env()
    tf = shutil.which("terraform", path=env["PATH"])
    assert tf is not None

    with VeluraAwsMockServer(EmulatorConfig(use_https=True, simulate_501_stubs=True)) as srv:
        sub_env = srv.subprocess_env(base_env=env)
        state_file = tmp_path / "emulator.tfstate"
        proc = subprocess.run(
            [
                tf,
                "apply",
                "-auto-approve",
                "-no-color",
                "-var-file=envs/emulator/terraform.tfvars",
                f"-var=aws_endpoint_url={srv.endpoint_url}",
                f"-state={state_file}",
            ],
            cwd=TF_DIR,
            env=sub_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"terraform apply failed:\n{proc.stdout}\n{proc.stderr}"
        assert "Apply complete! Resources: 23 added" in proc.stdout

        state = json.loads(state_file.read_text(encoding="utf-8"))
        outputs = state["outputs"]
        assert outputs["s3_gateway_endpoint_id"]["value"].startswith("vpce-")
        assert outputs["vpc_id"]["value"].startswith("vpc-")
        assert "velura-emulator-mrm-evidence" in outputs["lakehouse_buckets"]["value"].values()
