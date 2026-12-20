"""Run the upstream CEP patterns across a broker and Flink pod replacement."""
import ast
import json
import os
import re
import shutil
import sys
import time
from argparse import Namespace
from collections import Counter
from contextlib import closing
from pathlib import Path
from textwrap import dedent

from confluent_kafka import Consumer, KafkaError, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic

# Production Strimzi Kafka (streaming-data) unless explicitly overridden. Topics are
# recreated per run so offsets always start at 0 and no historical data leaks between runs.
BROKER = {'bootstrap.servers': os.environ.get('KAFKA_BOOTSTRAP_SERVERS', '127.0.0.1:9092')}
EVENTS = os.environ.get('EVENTS_TOPIC', 'app_events_replay')
ALERTS = os.environ.get('ALERTS_TOPIC', 'ato_alerts_cep')
REPLICATION = int(os.environ.get('KAFKA_REPLICATION_FACTOR', '3'))
SOURCE = Path('/source/stream')
LIMIT = 30000
PLAN = Path('/state/run.json')
CHECKPOINTS = Path('/state/checkpoints')


def submit(plan):
    # Keep the two Kafka schemas and MATCH_RECOGNIZE definitions upstream-owned.
    tree = ast.parse(Path('/tmp/pipelines/flink/ato_cep.py').read_text())
    patterns = ast.literal_eval(next(node.value for node in tree.body if isinstance(node, ast.Assign)
                                     and node.targets[0].id == 'PATTERNS'))
    source, sink = [dedent(node.value).replace('kafka:19092', BROKER['bootstrap.servers'])
                    for node in ast.walk(tree) if isinstance(node, ast.Constant)
                    and isinstance(node.value, str) and node.value.strip().startswith('CREATE TABLE')]
    # The fixed end is deliberately beyond the first producer's high-water mark.
    start = plan['events']
    source = source.replace("'earliest-offset'", f"'specific-offsets', 'scan.startup.specific-offsets' = 'partition:0,offset:{start}'")
    source = source.replace("'latest-offset'", f"'specific-offsets', 'scan.bounded.specific-offsets' = 'partition:0,offset:{start + LIMIT}'")
    sink = sink.replace("'connector' = 'kafka'", f"""'connector' = 'kafka', 'sink.delivery-guarantee' = 'exactly-once',
        'sink.transactional-id-prefix' = 'velura-ato-{plan['run']}', 'properties.transaction.timeout.ms' = '600000'""")
    settings = {
        'execution.target': 'local', 'parallelism.default': '1', 'table.dml-sync': 'true',
        'pipeline.name': 'ato_cep', 'restart-strategy.type': 'none',
        'taskmanager.memory.network.min': '32mb', 'taskmanager.memory.network.max': '32mb',
        'execution.checkpointing.interval': '5s', 'execution.checkpointing.storage': 'filesystem',
        'execution.checkpointing.dir': CHECKPOINTS.as_uri(), 'execution.checkpointing.num-retained': '10',
        'execution.checkpointing.externalized-checkpoint-retention': 'RETAIN_ON_CANCELLATION',
    }
    if 'checkpoint' in plan:
        settings['execution.state-recovery.path'] = Path(plan['checkpoint']).as_uri()
    statements = [f"SET '{key}' = '{value}'" for key, value in settings.items()]
    # One transactional writer for all three patterns.
    queries = [f"""SELECT session_id, CAST('{name}' AS STRING), first_ts, last_ts, payee_id, amount_vnd
        FROM app_events MATCH_RECOGNIZE (PARTITION BY session_id ORDER BY ts {body})"""
               for name, body in patterns.items()]
    statements.extend([source, sink, 'INSERT INTO ato_alerts_cep\n' + '\nUNION ALL\n'.join(queries)])
    pending = Path('/tmp/cep.pending')
    pending.write_text(';\n'.join(statements) + ';\n')
    pending.rename('/tmp/cep.sql')


def consumer(group='verify', eof=False):
    return Consumer({**BROKER, 'group.id': group, 'enable.auto.commit': False,
                     'isolation.level': 'read_committed', 'enable.partition.eof': eof})


def split_point():
    from check_ato_cep import expected
    from producer import load

    source = load(SOURCE / 'app_events', None, LIMIT)
    takeovers = expected(source)['takeover']
    # Cut through real takeovers: every reset arrives before the cut and every
    # transfer after it, so each match needs restored CEP state. The upstream
    # producer resumes inclusively by timestamp, so the cut must change received_ts.
    spans = {}
    for sid, rows in source[source.session_id.isin(takeovers)].groupby('session_id'):
        resets = rows.index[rows.event_type == 'password_reset']
        transfers = rows.index[rows.event_type == 'transfer']
        if len(resets) and len(transfers) and resets.max() < transfers.min():
            spans[sid] = (int(resets.max()) + 1, int(transfers.min()))
    clean = (source.received_ts.shift(1) < source.received_ts).to_numpy()
    cuts = [(sum(lo <= cut <= hi for lo, hi in spans.values()), -abs(cut - LIMIT // 2), cut)
            for cut in sorted({edge for span in spans.values() for edge in span})
            if LIMIT // 4 <= cut <= LIMIT * 3 // 4 and clean[cut]]
    count, _, split = max(cuts)
    return split, source.received_ts[split].isoformat(), sorted(
        sid for sid, (lo, hi) in spans.items() if lo <= split <= hi)


def produce(limit, start=None):
    from producer import main
    main(Namespace(config=Path('/tmp/generator/config.yaml'), stream_dir=SOURCE, topic='app_events',
                   target=EVENTS, replay_from=start, limit=limit, speed=0))


def prepare():
    admin = AdminClient(BROKER)
    metadata = admin.list_topics(timeout=20)
    existing = [name for name in (EVENTS, ALERTS) if name in metadata.topics]
    if existing:
        for future in admin.delete_topics(existing, request_timeout=20).values():
            future.result()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            names = admin.list_topics(timeout=10).topics
            if not any(name in names for name in (EVENTS, ALERTS)):
                break
            time.sleep(1)
        else:
            raise TimeoutError(f'topics {existing} were not deleted')
    topics = [NewTopic(name, num_partitions=1, replication_factor=REPLICATION,
                       config={'min.insync.replicas': '2', 'retention.ms': '-1'})
              for name in (EVENTS, ALERTS)]
    for future in admin.create_topics(topics, request_timeout=20).values():
        future.result()
    # Strimzi KRaft propagates new topic metadata asynchronously; wait for both
    # topics to have an elected leader before asking for watermark offsets.
    deadline = time.monotonic() + 60
    while True:
        metadata = admin.list_topics(timeout=20)
        ready = all(
            name in metadata.topics
            and metadata.topics[name].error is None
            and metadata.topics[name].partitions
            and all(p.leader >= 0 for p in metadata.topics[name].partitions.values())
            for name in (EVENTS, ALERTS)
        )
        if ready:
            break
        if time.monotonic() > deadline:
            raise TimeoutError(f'topics {(EVENTS, ALERTS)} not ready: '
                               f'{ {n: metadata.topics[n].error for n in (EVENTS, ALERTS) if n in metadata.topics} }')
        time.sleep(1)
    with closing(consumer()) as client:
        deadline = time.monotonic() + 30
        while True:
            try:
                events, alerts = [client.get_watermark_offsets(TopicPartition(topic, 0), timeout=10)[1]
                                  for topic in (EVENTS, ALERTS)]
                break
            except Exception:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)
    split, resume, straddlers = split_point()
    plan = dict(cluster=metadata.cluster_id, events=events, alerts=alerts, split=split, resume=resume,
                straddlers=straddlers, run=time.strftime('%Y%m%d%H%M%S'))
    if CHECKPOINTS.exists():
        shutil.rmtree(CHECKPOINTS)
    PLAN.write_text(json.dumps(plan))
    produce(split)
    submit(plan)


def progress():
    cli = Path('/tmp/cli.log')
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if cli.exists():
            text = cli.read_text()
            if '[ERROR]' in text:
                raise RuntimeError('Flink SQL failed')
            yield '[INFO] Complete execution of the SQL update statement.' in text
        time.sleep(1)
    raise TimeoutError('Flink SQL did not reach the expected checkpoint or finish')


def flink_log():
    return next(Path('/tmp').glob('flink-*-sql-client-*.log')).read_text()


def committed(client):
    return client.committed([TopicPartition(EVENTS, 0)], timeout=10)[0].offset


def checkpoint():
    plan = json.loads(PLAN.read_text())
    with closing(consumer('ato_cep')) as client:
        client.assign([TopicPartition(ALERTS, 0, plan['alerts'])])
        for finished in progress():
            if finished:
                raise RuntimeError('Flink finished before the remainder was produced')
            if committed(client) != plan['events'] + plan['split']:
                continue
            first = client.poll(2)
            if first is None:
                continue
            if first.error():
                raise RuntimeError(first.error())
            number, job = re.findall(r'Completed checkpoint (\d+) for job ([0-9a-f]{32})', flink_log())[-1]
            path = CHECKPOINTS / job / f'chk-{number}'
            size = (path / '_metadata').stat().st_size
            plan['checkpoint'] = str(path)
            PLAN.write_text(json.dumps(plan))
            print(json.dumps({'checkpoint': str(path), 'metadata_bytes': size,
                              'committed_offset': plan['events'] + plan['split'],
                              'first_committed_alert': first.offset()}))
            return


def recover():
    import pandas as pd

    plan = json.loads(PLAN.read_text())
    cluster = AdminClient(BROKER).list_topics(timeout=20).cluster_id
    with closing(consumer('ato_cep')) as client:
        low, high = client.get_watermark_offsets(TopicPartition(EVENTS, 0), timeout=10)
        if not cluster or cluster != plan['cluster'] or low > plan['events'] or high != plan['events'] + plan['split']:
            raise ValueError('Kafka cluster or input prefix changed across pod replacement')
        if committed(client) != high:
            raise ValueError('Kafka did not retain the checkpointed group offset')
    print(json.dumps({'broker_restarted': cluster, 'retained_events': high - plan['events'], 'offset': high}))
    produce(LIMIT - plan['split'], pd.Timestamp(plan['resume']))
    submit(plan)


def consume(topic, start):
    # Kafka transaction markers use offsets but are invisible in read_committed.
    with closing(consumer(eof=True)) as client:
        partition = TopicPartition(topic, 0, start)
        low, high = client.get_watermark_offsets(partition, timeout=10)
        if not low <= start < high:
            raise ValueError(f'{topic}: unexpected offsets {low}:{high} for {start}')
        client.assign([partition])
        while True:
            message = client.poll(10)
            if message is None:
                raise TimeoutError(f'{topic}: timed out before the partition end {high}')
            if message.error():
                if message.error().code() == KafkaError._PARTITION_EOF:
                    return
                raise ValueError(f'{topic}: {message.error()} at {message.offset()}')
            yield json.loads(message.value())


def verify():
    from check_ato_cep import expected
    from producer import load

    plan = json.loads(PLAN.read_text())
    for finished in progress():
        if finished:
            break
    log = flink_log()
    if not re.search(r'Restoring job .* from ', log) or not re.search(r'Job ato_cep \(.* to FINISHED\.', log):
        raise RuntimeError('Flink did not restore and finish the CEP job')
    source = load(SOURCE / 'app_events', None, LIMIT)
    for actual, wanted in zip(consume(EVENTS, plan['events']), source.event_id, strict=True):
        if actual['event_id'] != wanted:
            raise ValueError('Kafka replay differs from source arrival order')
    want = expected(source)
    found = Counter((a['pattern'], a['session_id']) for a in consume(ALERTS, plan['alerts']))
    matches = Counter((name, sid) for name, sessions in want.items() for sid in sessions)
    if found != matches or not all(want.values()):
        raise ValueError(f'CEP missing={sum((matches-found).values())}, extra={sum((found-matches).values())}, '
                         f'empty={[name for name, ids in want.items() if not ids]}')
    print(json.dumps({'app_events_consumed': len(source), 'cep_alerts_consumed': found.total(),
                      'patterns': {name: len(ids) for name, ids in want.items()}, 'session_mismatches': 0,
                      'restored_checkpoint': plan['checkpoint'], 'input_start_offset': plan['events'],
                      'restart_split': plan['split'], 'cross_restart_takeovers': len(plan['straddlers']),
                      'cross_restart_takeovers_alerted': sum(found['takeover', sid] == 1 for sid in plan['straddlers'])}))


if __name__ == '__main__':
    {'prepare': prepare, 'checkpoint': checkpoint, 'recover': recover, 'verify': verify}[sys.argv[1]]()
