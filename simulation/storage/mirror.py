"""Publish one immutable, independently readable medallion snapshot to private S3."""
import fcntl
import hashlib
import json
import os
import signal
from datetime import date
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen
from uuid import UUID

import boto3
import pyarrow as pa
from botocore.config import Config
from botocore.exceptions import ClientError
from deltalake import DeltaTable

ENDPOINT = 'http://bankops-seaweed:9000'
BUCKET = 'bankops-delta'
CURRENT = Path('/tables/current')
POINTER = 'current.json'
TABLES = {
    'bronze.raw_accounts', 'bronze.raw_cards', 'bronze.raw_customers', 'bronze.raw_disputes',
    'bronze.raw_merchants', 'bronze.raw_ref_province_mapping', 'bronze.raw_transactions',
    'silver.stg_customers', 'silver.stg_transactions', 'gold.dim_card', 'gold.dim_customer',
    'gold.dim_date', 'gold.dim_merchant', 'gold.fact_transaction', 'gold.feat_card_txn_stats_daily',
    'gold.label_transaction',
}
TRANSACTIONS = ('bronze.raw_transactions', 'silver.stg_transactions', 'gold.label_transaction',
                'gold.fact_transaction')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def deny_anonymous(key):
    try:
        with urlopen(f'{ENDPOINT}/{BUCKET}/{key}', timeout=5):
            raise RuntimeError('Unexpected anonymous access')
    except HTTPError as denied:
        require(denied.code == 403, 'Expected anonymous HTTP 403')


def connect():
    auth = json.loads(Path('/auth/config.json').read_text())['identities'][0]['credentials'][0]
    client = boto3.client('s3', endpoint_url=ENDPOINT, region_name='us-east-1',
                          aws_access_key_id=auth['accessKey'], aws_secret_access_key=auth['secretKey'],
                          config=Config(signature_version='s3v4', s3={'addressing_style': 'path'},
                                        request_checksum_calculation='when_required',
                                        connect_timeout=5, read_timeout=10, retries={'max_attempts': 2}))
    try:
        client.head_bucket(Bucket=BUCKET)
    except ClientError as error:
        if error.response['ResponseMetadata']['HTTPStatusCode'] != 404:
            raise
        client.create_bucket(Bucket=BUCKET)
    deny_anonymous('')
    options = {'AWS_ACCESS_KEY_ID': auth['accessKey'], 'AWS_SECRET_ACCESS_KEY': auth['secretKey'],
               'AWS_REGION': 'us-east-1', 'AWS_ENDPOINT_URL': ENDPOINT, 'AWS_ALLOW_HTTP': 'true',
               'AWS_VIRTUAL_HOSTED_STYLE_REQUEST': 'false'}
    return client, options


def keys(client, prefix):
    pages = client.get_paginator('list_objects_v2').paginate(Bucket=BUCKET, Prefix=prefix)
    return {item['Key'] for page in pages for item in page.get('Contents', [])}


def read(client, key):
    return client.get_object(Bucket=BUCKET, Key=key)['Body'].read()


def copy_snapshot(client, source, prefix, committed):
    files = sorted(p for p in source.rglob('*') if p.is_file())
    size = sum(p.stat().st_size for p in files)
    require(size <= 64 * 1024**2 and len(files) <= 2000, 'Snapshot exceeds mirror budget')
    existing = keys(client, prefix)
    digest = hashlib.sha256()
    expected = set()
    uploaded = 0
    for path in files:
        require(path.resolve().is_relative_to(source), 'Invalid source file')
        key = prefix + path.relative_to(source).as_posix()
        expected.add(key)
        data = path.read_bytes()
        if key not in existing:
            require(not committed, 'Missing object in committed snapshot')
            client.put_object(Bucket=BUCKET, Key=key, Body=data)
            uploaded += 1
        require(read(client, key) == data, f'S3 byte mismatch: {key}')
        digest.update(key.encode() + b'\0' + hashlib.sha256(data).digest())
    require(keys(client, prefix) == expected, 'Unexpected object set')
    deny_anonymous(prefix + 'report.json')
    print(f'unsigned bucket/object=403 signed GET byte match={len(files)} uploaded={uploaded} bytes={size}')
    return {"files": len(files), "bytes": size, "sha256": digest.hexdigest()}


def reconcile(report, prefix, options):
    # Read the actual S3 Delta logs and active Parquet files, not log row statistics.
    pa.set_cpu_count(1)
    pa.set_io_thread_count(2)
    raw = set()
    positives = 0
    as_of = date.fromisoformat(report['labelAsOf'])
    for name in (*TRANSACTIONS, *sorted(TABLES.difference(TRANSACTIONS))):
        uri = f's3://{BUCKET}/{prefix}' + name.replace('.', '/')
        delta = DeltaTable(uri, storage_options=options)
        require(delta.version() == 0, f'Expected a fresh snapshot: {name}')
        ds = delta.to_pyarrow_dataset()
        columns = ['transaction_id'] if name in TRANSACTIONS else ds.schema.names[:1]
        if name == 'gold.label_transaction':
            columns.extend(['is_fraud', 'label_as_of'])
        ids = set()
        rows = 0
        for batch in ds.to_batches(columns=columns, use_threads=False, batch_readahead=1, fragment_readahead=1):
            rows += batch.num_rows
            if name in TRANSACTIONS:
                ids.update(batch.column(0).to_pylist())
            if name == 'gold.label_transaction':
                require(not batch.column(1).null_count and set(batch.column(2).to_pylist()) == {as_of},
                        'Incomplete or stale labels')
                positives += sum(batch.column(1).to_pylist())
        require(rows == report['tables'][name] > 0, f'Delta row mismatch: {name}')
        if name == TRANSACTIONS[0]:
            raw = ids
            require(None not in raw and 0 < len(raw) < rows, 'Invalid bronze transaction keys')
        elif name in TRANSACTIONS:
            require(len(ids) == rows and (ids <= raw if name == 'gold.fact_transaction' else ids == raw),
                    f'Transaction key mismatch: {name}')
        print(f'Delta v0 {name} rows={rows}')
    require(0 < positives == report['positives'] < len(raw), 'Fraud count mismatch')
    print(f'Delta transaction IDs={len(raw)} positive labels={positives} asOf={as_of}')


def retained(pointer):
    if not pointer:
        return set()
    return {str(UUID(pointer[k])) for k in ('runId', 'previous') if pointer.get(k)}


def prune(client, keep):
    for key in keys(client, 'runs/'):
        if key.split('/')[1] not in keep:
            client.delete_object(Bucket=BUCKET, Key=key)


def publish(client, old, pointer):
    data = json.dumps(pointer, sort_keys=True).encode()
    try:
        client.put_object(Bucket=BUCKET, Key=POINTER, Body=data)
        require(read(client, POINTER) == data, 'Pointer read-back failed')
    except Exception:
        if old is None:
            client.delete_object(Bucket=BUCKET, Key=POINTER)
        else:
            client.put_object(Bucket=BUCKET, Key=POINTER, Body=old)
            require(read(client, POINTER) == old, 'Pointer rollback failed')
        raise


def main():
    # The CronJob forbids overlap; the PVC lock also excludes concurrent manual retries.
    lock = os.open('/runtime/client', os.O_RDONLY)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    source = CURRENT.resolve(strict=True)
    report = json.loads((source / 'report.json').read_text())
    run = str(UUID(report['runId']))
    require(source == CURRENT.parent / f'snapshot-{run}', 'Invalid snapshot link')
    require(set(report['tables']) == TABLES and report['goldChecks'] == 22 and report['sampleChecks'] == 500,
            'Incomplete source report')
    event = json.loads((source / 'lineage.json').read_text())
    require(event['eventType'] == 'COMPLETE' and event['run']['runId'] == run and
            {o['name']: o['outputFacets']['outputStatistics']['rowCount'] for o in event['outputs']} ==
            {'tables/current/' + t.replace('.', '/'): n for t, n in report['tables'].items()},
            'Lineage mismatch')
    client, options = connect()
    try:
        old = read(client, POINTER)
    except client.exceptions.NoSuchKey:
        old = None
    current = json.loads(old) if old is not None else {}
    previous = retained(current)
    prefix = f'runs/{run}/'
    prune(client, previous | {run})
    verification = copy_snapshot(client, source, prefix, run in previous)
    reconcile(report, prefix, options)
    require(CURRENT.resolve(strict=True) == source, 'Source changed before publication')
    if current.get('runId') != run:
        current = dict(runId=run, previous=current.get('runId'), prefix=prefix, **verification)
        publish(client, old, current)
    else:
        require(all(current[k] == v for k, v in verification.items()), 'Committed manifest mismatch')
    # Garbage collection is outside the publication transaction. A retry can resume it.
    prune(client, retained(current))
    print('Verified pointer:', json.dumps(current, sort_keys=True))


def terminate(*_):
    raise TimeoutError('Mirror deadline reached')


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, terminate)
    try:
        main()
    except ClientError as error:
        raise SystemExit(f"S3 operation {error.operation_name} failed: {error.response['Error']['Code']}") from None
