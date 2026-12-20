#!/usr/bin/env python3
"""Small S3 helper for the Velura backup CronJobs (boto3, path-style, SigV4).

Destination: SeaweedFS S3 in velura-sim (bucket bankops-delta, prefix backups/velura/).
Credentials come from environment (AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY);
the source MinIO credentials for the lakehouse mirror come from SRC_S3_*.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

STAMP_RE = re.compile(r"^(\d{8}T\d{6}Z)$")


def client(endpoint: str, key: str, secret: str):
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=key,
        aws_secret_access_key=secret,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3, "mode": "standard"}),
    )


def dst():
    return client(
        os.environ.get("S3_ENDPOINT", "http://bankops-seaweed.velura-sim.svc.cluster.local:9000"),
        os.environ["AWS_ACCESS_KEY_ID"],
        os.environ["AWS_SECRET_ACCESS_KEY"],
    )


def bucket() -> str:
    return os.environ.get("S3_BUCKET", "bankops-delta")


def put(args):
    s3 = dst()
    s3.upload_file(args.file, bucket(), args.key)
    size = os.path.getsize(args.file)
    head = s3.head_object(Bucket=bucket(), Key=args.key)
    if head["ContentLength"] != size:
        raise SystemExit(f"upload size mismatch for {args.key}: local {size}, remote {head['ContentLength']}")
    print(f"put s3://{bucket()}/{args.key} ({size} bytes)")


def get(args):
    dst().download_file(bucket(), args.key, args.file)
    print(f"got s3://{bucket()}/{args.key} -> {args.file}")


def ls(args):
    s3 = dst()
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket(), Prefix=args.prefix):
        for obj in page.get("Contents", []):
            print(f"{obj['Size']:>12} {obj['LastModified'].isoformat()} {obj['Key']}")


def prune(args):
    s3 = dst()
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=args.days)
    paginator = s3.get_paginator("list_objects_v2")
    deleted = 0
    for page in paginator.paginate(Bucket=bucket(), Prefix=args.prefix):
        for obj in page.get("Contents", []):
            rel = obj["Key"][len(args.prefix):].lstrip("/")
            stamp = rel.split("/", 1)[0]
            if not STAMP_RE.match(stamp) or stamp == args.keep:
                continue
            when = dt.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
            if when < cutoff:
                s3.delete_object(Bucket=bucket(), Key=obj["Key"])
                deleted += 1
    print(f"pruned {deleted} objects older than {args.days}d under s3://{bucket()}/{args.prefix}")


def sync_minio(args):
    src = client(args.src_endpoint, args.src_key, args.src_secret)
    out = dst()
    copied = skipped = total = 0
    paginator = src.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=args.src_bucket):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if key.endswith("/"):
                continue
            target = f"{args.dst_prefix.rstrip('/')}/{key}"
            try:
                head = out.head_object(Bucket=bucket(), Key=target)
                if head["ContentLength"] == obj["Size"]:
                    skipped += 1
                    total += obj["Size"]
                    continue
            except ClientError:
                pass
            body = src.get_object(Bucket=args.src_bucket, Key=key)["Body"].read()
            out.put_object(Bucket=bucket(), Key=target, Body=body)
            copied += 1
            total += obj["Size"]
    print(f"mirrored s3://{args.src_bucket} -> s3://{bucket()}/{args.dst_prefix}: {copied} copied, {skipped} unchanged, {total} bytes")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("put"); p.add_argument("file"); p.add_argument("key"); p.set_defaults(fn=put)
    p = sub.add_parser("get"); p.add_argument("key"); p.add_argument("file"); p.set_defaults(fn=get)
    p = sub.add_parser("ls"); p.add_argument("prefix", nargs="?", default="backups/velura/"); p.set_defaults(fn=ls)
    p = sub.add_parser("prune")
    p.add_argument("--prefix", default="backups/velura/")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--keep", required=True)
    p.set_defaults(fn=prune)
    p = sub.add_parser("sync-minio")
    p.add_argument("--src-endpoint", required=True)
    p.add_argument("--src-bucket", default="lakehouse")
    p.add_argument("--src-key", required=True)
    p.add_argument("--src-secret", required=True)
    p.add_argument("--dst-prefix", required=True)
    p.set_defaults(fn=sync_minio)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
