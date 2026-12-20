"""Publish a checked, complete snapshot of the synthetic export period."""
import json
from datetime import date, datetime, timezone
from pathlib import Path
from shutil import rmtree
from uuid import uuid4

from airflow import DAG
from airflow.decorators import task
from airflow.operators.bash import BashOperator


ROOT = Path('/tables')
SOURCE = Path('/source/core-banking-export/transactions')
START, END = date(2026, 1, 2), date(2026, 10, 16)


@task
def prepare_snapshot():
    exports = sorted(date.fromisoformat(p.name.split('=')[1]) for p in SOURCE.glob('export_date=*'))
    if len(exports) != (END - START).days + 1 or exports[0] != START or exports[-1] != END:
        raise ValueError('Incomplete export series')
    current = (ROOT / 'current').resolve()
    for old in ROOT.glob('snapshot-*'):
        if old != current:
            rmtree(old)
    key = str(uuid4())
    (ROOT / f'snapshot-{key}').mkdir()
    Path('/tmp/run-id').write_text(key)


@task
def publish_checked_delta():
    key = Path('/tmp/run-id').read_text()
    snapshot = ROOT / f'snapshot-{key}'
    report = json.loads((snapshot / 'report.json').read_text())
    if report['runId'] != key or report['goldChecks'] != 22 or report['sampleChecks'] != 500:
        raise ValueError('Incomplete quality gate report')
    producer = 'urn:velura-sim:batch:medallion'
    event = {
        'eventType': 'COMPLETE', 'eventTime': datetime.now(timezone.utc).isoformat(),
        'producer': producer,
        'schemaURL': 'https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent',
        'run': {'runId': key},
        'job': {'namespace': 'velura-sim', 'name': 'velura_medallion'},
        'inputs': [{'namespace': 'pvc://velura-sim/replay', 'name': f'corpus/source/{name}'}
                   for name in report['sources']],
        'outputs': []
    }
    for name, rows in report['tables'].items():
        delta_log = snapshot / name.replace('.', '/') / '_delta_log'
        if rows < 1 or not (delta_log / '00000000000000000000.json').is_file():
            raise ValueError(f'Missing Delta commit: {name}')
        event['outputs'].append({
            'namespace': 'pvc://velura-sim/batch-delta', 'name': 'tables/current/' + name.replace('.', '/'),
            'outputFacets': {'outputStatistics': {
                '_producer': producer,
                '_schemaURL': 'https://openlineage.io/spec/facets/1-0-2/OutputStatisticsOutputDatasetFacet.json#/$defs/OutputStatisticsOutputDatasetFacet',
                'rowCount': rows
            }}
        })
    (snapshot / 'lineage.json').write_text(json.dumps(event, indent=2) + '\n')
    publish = ROOT / '.publish'
    publish.unlink(missing_ok=True)
    publish.symlink_to(snapshot.name)
    publish.replace(ROOT / 'current')
    Path('/tmp/published').touch()


with DAG('velura_medallion', start_date=datetime(2026, 1, 1), schedule=None, catchup=False,
         max_active_runs=1, tags=['velura-sim', 'synthetic']) as dag:
    transform = BashOperator(task_id='spark_delta_medallion', do_xcom_push=False,
                             bash_command='PYTHONPATH=/runtime/spark/python python -u /app/transform.py')
    prepare_snapshot() >> transform >> publish_checked_delta()
