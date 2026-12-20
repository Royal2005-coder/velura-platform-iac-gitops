"""S3 access to the lakehouse bucket (MinIO in kubeflow; keys from AWS_* env)."""
import io
import os

import boto3
import pandas as pd
import pyarrow.parquet as pq
from botocore.config import Config

BUCKET = os.environ.get("S3_BUCKET", "lakehouse")
GOLD_PREFIX = os.environ.get("S3_GOLD_PREFIX", "gold")


def client():
    return boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT"],
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
        region_name="us-east-1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def ensure_bucket(bucket=None):
    c = client()
    b = bucket or BUCKET
    try:
        c.head_bucket(Bucket=b)
    except Exception:
        c.create_bucket(Bucket=b)
    return b


def list_keys(prefix, bucket=None):
    c = client()
    b = bucket or BUCKET
    keys, token = [], None
    while True:
        kw = {"Bucket": b, "Prefix": prefix}
        if token:
            kw["ContinuationToken"] = token
        resp = c.list_objects_v2(**kw)
        keys.extend(o["Key"] for o in resp.get("Contents", []))
        if not resp.get("IsTruncated"):
            break
        token = resp.get("NextContinuationToken")
    return keys


def read_parquet(prefix, bucket=None, columns=None):
    """Every parquet object under s3://<bucket>/<prefix>/ as one DataFrame."""
    c = client()
    b = bucket or BUCKET
    keys = [k for k in list_keys(prefix, b) if k.endswith(".parquet")]
    if not keys:
        raise FileNotFoundError(f"no parquet under s3://{b}/{prefix}")
    frames = []
    for k in keys:
        body = c.get_object(Bucket=b, Key=k)["Body"].read()
        frames.append(pq.read_table(io.BytesIO(body), columns=columns).to_pandas())
    return pd.concat(frames, ignore_index=True)


def read_key(key, bucket=None):
    c = client()
    b = bucket or BUCKET
    return c.get_object(Bucket=b, Key=key)["Body"].read()


def write_bytes(data, key, bucket=None):
    c = client()
    b = bucket or BUCKET
    c.put_object(Bucket=b, Key=key, Body=data)
    return f"s3://{b}/{key}"


def write_parquet(df, key, bucket=None):
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    return write_bytes(buf.getvalue(), key, bucket)
