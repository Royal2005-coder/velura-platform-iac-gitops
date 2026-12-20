"""One synthetic business day per Kubernetes Job, including retries."""
import json
import os
import time
from pathlib import Path

import pandas as pd
import psycopg
import redis
from psycopg.types.json import Jsonb

from model import score
from sources import load

START = pd.Timestamp('2026-07-10')
END = pd.Timestamp('2026-10-15')


def alerts(events):
    ordered = events.sort_values(['session_id', 'event_ts', 'event_id'])
    last = None
    for e in ordered.itertuples():
        sid = e.session_id
        if sid != last:
            last = sid
            reset = login = None
            added = {}
            split = {}
            detected = False
        if not detected:
            if e.event_type == 'password_reset':
                reset = e.event_ts
            elif e.event_type == 'login':
                login = e.event_ts
            elif (e.event_type == 'biometric_verify' and e.result == 'failed'
                  and e.reason == 'new_device' and e.is_new_device
                  and reset is not None and login is not None and reset <= login
                  and e.event_ts - reset <= pd.Timedelta(minutes=3)):
                yield sid, 'blocked_after_reset'
                detected = True
            elif e.event_type == 'add_payee' and login is not None:
                added[e.payee_id] = e.event_ts
            elif e.event_type == 'transfer' and e.payee_id in added:
                if e.event_ts - login > pd.Timedelta(minutes=10):
                    continue
                if reset is not None and reset <= login and e.is_new_device and e.amount_vnd >= 10_000_000:
                    yield sid, 'new_device'
                    detected = True
                if 9_000_000 <= e.amount_vnd < 10_000_000:
                    split[e.payee_id] = split.get(e.payee_id, 0) + 1
                    if split[e.payee_id] >= 2:
                        yield sid, 'split_transfer'
                        detected = True


def stream(cache, job, name, rows):
    """Rebuild a job-scoped stream from the durable source on retry."""
    key = f'feed:{job}:{name}'
    ordered = rows.sort_values('received_ts', kind='stable')
    pipe = cache.pipeline()
    pipe.delete(key)
    for payload in ordered.to_json(orient='records', lines=True, date_format='iso', date_unit='us').splitlines():
        pipe.xadd(key, {'data': payload})
    pipe.expire(key, 7200)
    pipe.execute()
    records = [json.loads(fields[b'data']) for _, fields in cache.xrange(key)]
    if len(records) != len(rows):
        raise RuntimeError('incomplete stream delivery')
    result = pd.DataFrame(records)
    for col in result.columns:
        if col.endswith('_ts'):
            result[col] = pd.to_datetime(result[col])
    return result


def connect(cache):
    for attempt in range(6):
        try:
            cache.ping()
            return psycopg.connect(connect_timeout=5)
        except (redis.ConnectionError, psycopg.OperationalError):
            if attempt == 5:
                raise
            time.sleep(2)


def run():
    job = os.environ['REPLAY_ID']
    cache = redis.Redis(host='redis', password=os.environ['REDIS_PASSWORD'], socket_timeout=5)
    with connect(cache) as db:
        if not db.execute('select pg_try_advisory_xact_lock(728001)').fetchone()[0]:
            raise RuntimeError('Replay already running')
        db.execute(Path('/app/schema.sql').read_text())
        previous = db.execute('select report from runs where job=%s', (job,)).fetchone()
        if previous:
            return previous[0]
        last = db.execute('select cycle,day from runs order by cycle desc, day desc limit 1').fetchone()
        cycle, day = (last[0], pd.Timestamp(last[1]) + pd.Timedelta(days=1)) if last else (1, START)
        if day > END:
            cycle, day = cycle + 1, START
        tx, events, quality = load(Path('/data/corpus'))
        tomorrow = day + pd.Timedelta(days=1)
        batch = tx[(tx.auth_ts >= day) & (tx.auth_ts < tomorrow)]
        active = events.groupby('session_id').event_ts.transform('min')
        mobile = events[(active >= day) & (active < tomorrow)]
        if quality['invalid_quarantined'] != 1 or not all(quality[k] for k in ('retries','duplicate_exports','late_over_5m')):
            raise ValueError('unexpected source quality distribution')
        if not len(mobile) or len(batch) < 100 or batch.auth_id.duplicated().any() or not batch.amount_vnd.between(1, 10**10).all():
            raise ValueError('quality gate failed')
        mobile = stream(cache, job, 'app', mobile)
        hits = list(alerts(mobile))
        batch = stream(cache, job, 'auth', batch.drop(columns=['reported_ts','is_confirmed_fraud']))
        batch['reported_ts'] = pd.Series(pd.NaT, index=batch.index, dtype=tx.reported_ts.dtype)
        batch['is_confirmed_fraud'] = False
        decisions, metrics, model = score(pd.concat([tx[tx.auth_ts < day], batch], ignore_index=True), day)
        if (decisions.auth_id.duplicated().any() or set(batch.auth_id) != set(decisions.auth_id)
                or not decisions.score.between(0, 1).all() or not model or not metrics['model_version']):
            raise ValueError('incomplete model inference')
        version = metrics['model_version']
        db.execute('insert into models values (%s,%s) on conflict do nothing', (version, model))
        report = dict(cycle=cycle, day=str(day.date()), source_quality=quality, app_events=len(mobile),
                      stream_auth=len(batch), stream_app=len(mobile),
                      takeovers=len(hits), authorizations=len(batch), decisions=decisions.decision.value_counts().to_dict(),
                      late=int(((batch.received_ts-batch.auth_ts).dt.total_seconds()>300).sum()), model=metrics)
        json.dumps(report, allow_nan=False)
        db.execute('insert into runs values (%s,%s,%s,%s)', (job, cycle, day.date(), Jsonb(report)))
        with db.cursor() as cur:
            with cur.copy('copy decisions from stdin') as writer:
                for r in batch.merge(decisions, on=['auth_id','card_id'], validate='one_to_one').itertuples():
                    writer.write_row((job, cycle, r.auth_id, r.card_id, r.auth_ts, r.received_ts, r.amount_vnd,
                                      r.currency, r.channel, r.score, r.decision, version))
            cur.executemany('insert into alerts values (%s,%s,%s)', [(job,s,k) for s,k in hits])
        if db.execute('select count(*) from decisions where job=%s',(job,)).fetchone()[0] != len(batch):
            raise ValueError('decision journal mismatch')
        db.execute('delete from runs where cycle < %s', (cycle-1,))
        db.execute('delete from models where not exists (select from decisions where decisions.version=models.version)')
        features = batch.groupby('card_id').amount_vnd.agg(['count','sum'])
        pipe = cache.pipeline()
        for card, count, total in features.itertuples():
            pipe.set(f'features:{job}:{card}',json.dumps({'count':count,'amount_vnd':total}),ex=7200)
        if not all(pipe.execute()):
            raise RuntimeError('feature publication failed')
        if not cache.get(f'features:{job}:{features.index[0]}'):
            raise RuntimeError('feature readback failed')
        return report


if __name__ == '__main__':
    print(json.dumps(run(), allow_nan=False))
