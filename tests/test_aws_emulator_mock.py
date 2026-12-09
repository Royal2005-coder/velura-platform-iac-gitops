"""Live integration tests for velura_aws_mock, TLS CA isolation, and fail-closed scripts."""

from __future__ import annotations

import os
import subprocess
import uuid
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from velura_aws_mock import (
    EmulatorConfig,
    VeluraAwsMockServer,
    build_emulator_env,
    emulator_boto3_client,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_tls_ca_bundle_never_mutates_global_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel_proxy_ca = "/tmp/proxy_cert_sentinel_test.pem"
    monkeypatch.setenv("AWS_CA_BUNDLE", sentinel_proxy_ca)

    with VeluraAwsMockServer(EmulatorConfig(use_https=True)) as srv:
        assert srv.cert_path is not None and srv.cert_path.exists()

        sub_env = build_emulator_env(
            endpoint_url=srv.endpoint_url,
            ca_bundle_path=srv.cert_path,
        )
        # Subprocess env receives emulator cert & endpoint without touching global os.environ
        assert sub_env["AWS_ENDPOINT_URL"] == srv.endpoint_url
        assert sub_env["VELURA_EMULATOR_CA_BUNDLE"] == str(srv.cert_path)
        assert sub_env["AWS_CA_BUNDLE"] == str(srv.cert_path)
        assert sub_env["EMULATOR_TELEMETRY"] == "off"
        assert os.environ["AWS_CA_BUNDLE"] == sentinel_proxy_ca

        # boto3 client talks HTTPS to local mock using verify=srv.cert_path while global env stays untouched
        sts = emulator_boto3_client("sts", endpoint_url=srv.endpoint_url, ca_bundle=srv.cert_path)
        ident = sts.get_caller_identity()
        assert "Account" in ident
        assert os.environ["AWS_CA_BUNDLE"] == sentinel_proxy_ca


def test_aws_mock_s3_kms_sts_iam_ec2_live_https() -> None:
    with VeluraAwsMockServer(EmulatorConfig(use_https=True, simulate_501_stubs=False)) as srv:
        s3 = emulator_boto3_client("s3", endpoint_url=srv.endpoint_url, ca_bundle=srv.cert_path)
        kms = emulator_boto3_client("kms", endpoint_url=srv.endpoint_url, ca_bundle=srv.cert_path)
        iam = emulator_boto3_client("iam", endpoint_url=srv.endpoint_url, ca_bundle=srv.cert_path)
        ec2 = emulator_boto3_client("ec2", endpoint_url=srv.endpoint_url, ca_bundle=srv.cert_path)

        # S3 bucket + object roundtrip (Barman PITR / Evidence Pack)
        bucket = f"velura-smoke-{uuid.uuid4().hex[:8]}"
        s3.create_bucket(
            Bucket=bucket,
            CreateBucketConfiguration={"LocationConstraint": "ap-southeast-1"},
        )
        s3.put_object(Bucket=bucket, Key="m01/16_mrm_gate_verdict.json", Body=b'{"verdict":"PASS"}')
        obj = s3.get_object(Bucket=bucket, Key="m01/16_mrm_gate_verdict.json")
        assert obj["Body"].read() == b'{"verdict":"PASS"}'

        # KMS CreateKey, TagResource, DescribeKey, Encrypt, Decrypt
        key = kms.create_key(Description="velura-cmk")["KeyMetadata"]
        key_id = key["KeyId"]
        kms.tag_resource(
            KeyId=key_id,
            Tags=[{"TagKey": "Environment", "TagValue": "emulator"}],
        )
        desc = kms.describe_key(KeyId=key_id)
        assert desc["KeyMetadata"]["KeyId"] == key_id
        ct = kms.encrypt(KeyId=key_id, Plaintext=b"velura-secret-payload")["CiphertextBlob"]
        pt = kms.decrypt(CiphertextBlob=ct)["Plaintext"]
        assert pt == b"velura-secret-payload"

        # IAM Cross-Account Role
        trust = '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"AWS":"arn:aws:iam::414351767826:root"},"Action":"sts:AssumeRole"}]}'
        role = iam.create_role(
            RoleName=f"velura-smoke-role-{uuid.uuid4().hex[:8]}",
            AssumeRolePolicyDocument=trust,
        )
        assert role["Role"]["RoleName"].startswith("velura-smoke-role-")

        # EC2 VPC, Subnet, RouteTable, S3 Gateway Endpoint
        vpc_id = ec2.create_vpc(CidrBlock="10.42.0.0/16")["Vpc"]["VpcId"]
        subnet_id = ec2.create_subnet(VpcId=vpc_id, CidrBlock="10.42.1.0/24")["Subnet"]["SubnetId"]
        rt_id = ec2.create_route_table(VpcId=vpc_id)["RouteTable"]["RouteTableId"]
        vpce = ec2.create_vpc_endpoint(
            VpcId=vpc_id,
            ServiceName="com.amazonaws.ap-southeast-1.s3",
            VpcEndpointType="Gateway",
            RouteTableIds=[rt_id],
        )
        assert subnet_id.startswith("subnet-")
        assert vpce["VpcEndpoint"]["VpcEndpointType"] == "Gateway"


def test_aws_emulator_501_stub_simulation_mode() -> None:
    with VeluraAwsMockServer(EmulatorConfig(use_https=True, simulate_501_stubs=True)) as srv:
        ec2 = emulator_boto3_client("ec2", endpoint_url=srv.endpoint_url, ca_bundle=srv.cert_path)
        kms = emulator_boto3_client("kms", endpoint_url=srv.endpoint_url, ca_bundle=srv.cert_path)

        vpc_id = ec2.create_vpc(CidrBlock="10.42.0.0/16")["Vpc"]["VpcId"]
        rt_id = ec2.create_route_table(VpcId=vpc_id)["RouteTable"]["RouteTableId"]
        vpce = ec2.create_vpc_endpoint(
            VpcId=vpc_id,
            ServiceName="com.amazonaws.ap-southeast-1.s3",
            VpcEndpointType="Gateway",
            RouteTableIds=[rt_id],
        )
        assert vpce["VpcEndpoint"]["VpcEndpointId"].startswith("vpce-")

        with pytest.raises(ClientError) as exc_sub:
            ec2.create_subnet(VpcId=vpc_id, CidrBlock="10.42.1.0/24")
        assert exc_sub.value.response["ResponseMetadata"]["HTTPStatusCode"] == 501

        key_id = kms.create_key(Description="compat-key")["KeyMetadata"]["KeyId"]
        with pytest.raises(ClientError) as exc_tag:
            kms.tag_resource(KeyId=key_id, Tags=[{"TagKey": "k", "TagValue": "v"}])
        assert exc_tag.value.response["ResponseMetadata"]["HTTPStatusCode"] == 501


def test_deploy_scripts_fail_closed_without_cluster_or_workspace_creds(tmp_path: Path) -> None:
    k3s_script = REPO_ROOT / "scripts" / "deploy_k3s_gitops.sh"
    db_script = REPO_ROOT / "scripts" / "deploy_databricks.sh"
    start_script = REPO_ROOT / "scripts" / "start_aws_emulator.sh"
    install_script = REPO_ROOT / "scripts" / "install_tools.sh"

    for sc in (k3s_script, db_script, start_script, install_script):
        assert os.access(sc, os.X_OK), f"Script must be executable: {sc}"

    assert "--telemetry off" in start_script.read_text(encoding="utf-8")
    assert "EMULATOR_TELEMETRY=off" in start_script.read_text(encoding="utf-8")

    # deploy_k3s_gitops.sh fails closed when KUBECONFIG is missing
    env_k3s = dict(os.environ)
    env_k3s["KUBECONFIG"] = str(tmp_path / "nonexistent-kubeconfig")
    res_k3s = subprocess.run([str(k3s_script)], env=env_k3s, capture_output=True, text=True, check=False)
    assert res_k3s.returncode != 0
    assert "Fail-closed" in res_k3s.stderr

    # deploy_databricks.sh fails closed when DATABRICKS_HOST is absent
    env_db = dict(os.environ)
    env_db.pop("DATABRICKS_HOST", None)
    env_db.pop("DATABRICKS_TOKEN", None)
    res_db = subprocess.run([str(db_script)], env=env_db, capture_output=True, text=True, check=False)
    assert res_db.returncode != 0
    assert "Fail-closed" in res_db.stderr
