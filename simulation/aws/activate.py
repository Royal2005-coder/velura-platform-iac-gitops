"""Inspect Singapore inventory or initialize a private, short-lived dev evidence prefix."""

import argparse
import hashlib
import json
import re
import secrets
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

REGION = "ap-southeast-1"
PREFIX = "replay/"
LIMIT = 100 * 1024**2
CONFIG = Config(
    ignore_configured_endpoint_urls=True,
    retries={"total_max_attempts": 2},
    connect_timeout=5,
    read_timeout=15,
)
BLOCK = dict.fromkeys(
    ["BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"], True
)


def guard(expected, dev, prod):
    if (
        not re.fullmatch(r"[0-9]{12}", expected)
        or dev["Account"] != expected
        or expected == prod
        or ":assumed-role/" not in dev["Arn"]
    ):
        raise ValueError("A separate dev account and matching assumed role are required")


def inventory(ec2):
    for name, key in [
        ("describe_vpcs", "Vpcs"),
        ("describe_subnets", "Subnets"),
        ("describe_instances", "Reservations"),
        ("describe_route_tables", "RouteTables"),
    ]:
        pages = ec2.get_paginator(name).paginate()
        entries = [x for page in pages for x in page[key]]
        if key == "Reservations":
            print("instances", sum(len(x["Instances"]) for x in entries))
        elif key == "Subnets":
            for subnet in entries:
                print(
                    subnet["SubnetId"],
                    subnet["VpcId"],
                    subnet["AvailabilityZone"],
                    "autoPublicIp",
                    subnet["MapPublicIpOnLaunch"],
                )
        else:
            print(key, len(entries))
    print("Read-only inventory. No worker launch or private routing approval.")


def provision(s3, account):
    state = Path.home() / ".local/state/velura-aws" / account
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    receipt = state / "bucket"
    if receipt.exists():
        name = receipt.read_text().strip()
        if not re.fullmatch("velura-sim-dev-" + account + "-[0-9a-f]{12}", name):
            raise ValueError("Unknown bucket receipt")
        s3.head_bucket(Bucket=name, ExpectedBucketOwner=account)
    else:
        name = f"velura-sim-dev-{account}-{secrets.token_hex(6)}"
        s3.create_bucket(
            Bucket=name,
            CreateBucketConfiguration={"LocationConstraint": REGION},
            ObjectOwnership="BucketOwnerEnforced",
        )
        receipt.write_text(name)
    print("Dev bucket:", name)
    target = {"Bucket": name, "ExpectedBucketOwner": account}
    s3.put_public_access_block(**target, PublicAccessBlockConfiguration=BLOCK)
    s3.put_bucket_encryption(
        **target,
        ServerSideEncryptionConfiguration={
            "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
        },
    )
    arn = "arn:aws:s3:::" + name
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "RequireTLS",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:*",
                "Resource": [arn, arn + "/*"],
                "Condition": {"Bool": {"aws:SecureTransport": "false"}},
            },
            {
                "Sid": "RejectWritesOutsideReplay",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:PutObject",
                "NotResource": arn + "/" + PREFIX + "*",
            },
        ],
    }
    s3.put_bucket_policy(**target, Policy=json.dumps(policy))
    s3.put_bucket_lifecycle_configuration(
        **target,
        LifecycleConfiguration={
            "Rules": [
                {
                    "ID": "expire-dev-replay",
                    "Status": "Enabled",
                    "Filter": {"Prefix": PREFIX},
                    "Expiration": {"Days": 7},
                    "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1},
                }
            ]
        },
    )
    if s3.get_public_access_block(**target)["PublicAccessBlockConfiguration"] != BLOCK:
        raise RuntimeError("Public access block missing")
    if s3.get_bucket_lifecycle_configuration(**target)["Rules"][0]["Expiration"]["Days"] != 7:
        raise RuntimeError("Lifecycle missing")
    if json.loads(s3.get_bucket_policy(**target)["Policy"]) != policy:
        raise RuntimeError("Bucket policy mismatch")
    verify_upload(s3, target)


def verify_upload(s3, target):
    payload = b'{"synthetic":true,"project":"velura-sim"}\n'
    total = sum(
        obj["Size"]
        for page in s3.get_paginator("list_objects_v2").paginate(**target)
        for obj in page.get("Contents", [])
    )
    if total + len(payload) > LIMIT:
        raise ValueError("Dev storage limit exceeded")
    key = PREFIX + "health.json"
    s3.put_object(**target, Key=key, Body=payload, ServerSideEncryption="AES256")
    response = s3.get_object(**target, Key=key)
    if response["ServerSideEncryption"] != "AES256" or response["Body"].read() != payload:
        raise RuntimeError("Encrypted round trip failed")
    print("Verified", key, hashlib.sha256(payload).hexdigest())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["inventory", "init-s3"])
    parser.add_argument("--account", required=True)
    args = parser.parse_args()
    session = boto3.Session(profile_name="velura-dev", region_name=REGION)
    dev = session.client("sts", config=CONFIG).get_caller_identity()
    prod = (
        boto3.Session(profile_name="velura-prod", region_name=REGION)
        .client("sts", config=CONFIG)
        .get_caller_identity()["Account"]
    )
    guard(args.account, dev, prod)
    if args.action == "inventory":
        inventory(session.client("ec2", config=CONFIG))
    else:
        provision(session.client("s3", config=CONFIG), args.account)


if __name__ == "__main__":
    try:
        main()
    except (BotoCoreError, ClientError, ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
