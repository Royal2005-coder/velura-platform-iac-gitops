"""Event-time backfill into a per-run Redis, then per-card read-before-push scoring inputs."""
import json
import os
import resource
from collections import defaultdict, deque
from datetime import timedelta
from pathlib import Path

import feast
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import redis

import fraud_features as upstream

REPLAY = json.loads(os.environ['REPLAY_METRICS'])
DAY = pd.Timestamp(REPLAY['day'])
END = DAY + pd.Timedelta(days=1)
VIEWS = (upstream.card_txn_stats_daily, upstream.card_profile, upstream.card_auth_realtime, upstream.card_device)
PAIR = ['card_id', 'device_id']


def read(path, columns):
    return pq.read_table('/source/' + path, columns=columns.split(), partitioning=None, use_threads=False).to_pandas()


def daily(fact):
    # DP3 latest active day per card, including disputes known by midnight.
    fact = fact[(fact.status == 'settled') & (fact.txn_ts < DAY)]
    disputes = read('core_banking/disputes.parquet', 'transaction_id reported_ts')
    disputes = disputes[disputes.reported_ts < DAY].merge(fact[['transaction_id', 'card_id']])
    last = fact.groupby('card_id').txn_ts.max().to_frame('payment')
    last['dispute'] = disputes.groupby('card_id').reported_ts.max()
    event = last.max(axis=1).dt.floor('D') + pd.Timedelta(days=1)
    age = fact.card_id.map(event) - fact.txn_ts
    month = fact[age <= pd.Timedelta(days=30)].groupby('card_id')
    quarter = fact[age <= pd.Timedelta(days=90)].copy()
    quarter['ecom'] = quarter.channel.eq('ecom')
    quarter['foreign'] = quarter.currency.ne('VND')
    q = quarter.groupby('card_id')
    recent = disputes.card_id.map(event) - disputes.reported_ts <= pd.Timedelta(days=180)
    result = pd.DataFrame(dict(event_timestamp=event, stats_ts=event, created=event,
                               avg_amount_90d=q.amount_vnd.mean(), std_amount_90d=q.amount_vnd.std(ddof=0),
                               ecom_ratio_90d=q.ecom.mean(), foreign_txn_ratio_90d=q.foreign.mean()))
    result['txn_count_30d'] = month.size().reindex(event.index, fill_value=0)
    result['distinct_merchants_30d'] = month.merchant_id.nunique().reindex(event.index, fill_value=0)
    result['dispute_count_180d'] = disputes[recent].groupby('card_id').size().reindex(event.index, fill_value=0)
    return result.reset_index()


def realtime(auth):
    mapping = read('core_banking/ref_province_mapping.parquet', 'old_province_name new_unit_name')
    units = dict(zip(mapping.old_province_name, mapping.new_unit_name))
    units.update({name: name for name in mapping.new_unit_name})
    windows = defaultdict(deque)
    minute10, hour = timedelta(minutes=10), timedelta(hours=1)
    latest, updates = {}, {}
    for row in auth.itertuples():
        ts = row.auth_ts
        recent = windows[row.card_id]
        while recent and recent[0][0] < ts - hour:
            recent.popleft()
        recent.append((ts, row.amount_vnd, row.merchant_id, units[row.geo_city]))
        if ts < DAY and not row.last_before_day:
            continue
        state = dict(card_id=row.card_id, rt_ts=ts, event_timestamp=ts,
                     auth_count_10m=sum(r[0] >= ts - minute10 for r in recent),
                     amount_sum_1h=sum(r[1] for r in recent),
                     distinct_merchants_1h=len({r[2] for r in recent}),
                     distinct_units_1h=len({r[3] for r in recent}))
        if ts < DAY:
            latest[row.card_id] = state
        else:
            updates[row.auth_id] = state
    return pd.DataFrame(latest.values()), updates


def inputs():
    fact = read('core-banking-export/transactions',
                'transaction_id txn_ts card_id merchant_id amount_vnd channel currency auth_method status created_ts')
    fact = fact.sort_values('created_ts').drop_duplicates('transaction_id')
    auth = read('stream/card_authorizations',
                'auth_id auth_ts received_ts card_id device_id merchant_id geo_city amount_vnd channel')
    auth = auth[(auth.amount_vnd > 0) & (auth.auth_ts < END)].sort_values('received_ts', kind='stable')
    auth = auth.drop_duplicates('auth_id').sort_values(['auth_ts', 'auth_id'])
    before = auth[auth.auth_ts < DAY]
    auth['last_before_day'] = auth.index.isin(before.drop_duplicates('card_id', keep='last').index)
    rt, updates = realtime(auth)
    devices = before.dropna(subset=['device_id']).drop_duplicates(PAIR)[PAIR + ['auth_ts']]
    devices = devices.rename(columns={'auth_ts': 'first_seen_ts'})
    devices['event_timestamp'] = devices.first_seen_ts
    cards = read('core_banking/cards.parquet', 'card_id card_type network issue_ts')
    cards = cards[cards.issue_ts < END].rename(columns={'issue_ts': 'card_issue_ts'})
    cards['event_timestamp'] = cards.card_issue_ts
    today = auth[auth.auth_ts >= DAY].copy()
    today['transaction_id'] = today.auth_id.str.replace('auth_', 'txn_', regex=False)
    today = today.merge(fact[['transaction_id', 'currency', 'auth_method']], validate='one_to_one')
    assert len(today) == len(updates) == REPLAY['authorizations']
    today['device_id'] = today.device_id.fillna(upstream.NO_DEVICE)
    return (daily(fact), cards, rt, devices), today, updates


def materialize(frames):
    store = feast.FeatureStore(repo_path='/app')
    objects = [upstream.card, upstream.device, upstream.auth_request]
    for view, frame in zip(VIEWS, frames, strict=True):
        source = view.batch_source
        path = f'/tmp/{source.name}.parquet'
        frame.to_parquet(path, index=False)
        # Preserve the pinned upstream schema, PushSources, service and on-demand function.
        view.batch_source = feast.FileSource(name=source.name, path=path,
                                             timestamp_field=source.timestamp_field,
                                             created_timestamp_column=source.created_timestamp_column)
        objects.append(view.batch_source)
        if view.stream_source:
            view.stream_source.batch_source = view.batch_source
            objects.append(view.stream_source)
        else:
            view.data_source = view.batch_source
    store.apply([*objects, *VIEWS, upstream.fraud_request_features, upstream.fraud_model_v1])
    start = min(frame.event_timestamp.min() for frame in frames) - timedelta(seconds=1)
    store.materialize(start.to_pydatetime(), END.to_pydatetime())
    store = feast.FeatureStore(repo_path='/app')
    for view, frame in zip(VIEWS, frames, strict=True):
        keys = PAIR if view is upstream.card_device else ['card_id']
        fields = [f.name for f in view.features]
        refs = [f'{view.name}:{name}' for name in fields]
        for i in range(0, len(frame), 500):
            offline = frame.iloc[i:i + 500].reset_index(drop=True)
            online = store.get_online_features(features=refs, entity_rows=offline[keys].to_dict('records')).to_df()
            pd.testing.assert_frame_equal(online[keys + fields], offline[keys + fields], check_dtype=False,
                                          rtol=1e-10, atol=1e-8)
    return store


def lookup(store, frames, today, updates):
    service = store.get_feature_service('fraud_model_v1')
    features = [f.name for view in service.feature_view_projections for f in view.features]
    assert len(set(features)) == len(features) == 20
    stats, profiles, rt, devices = frames
    stats = stats.set_index('card_id')
    issued = profiles.set_index('card_id').card_issue_ts
    previous = rt.set_index('card_id').to_dict('index')
    seen = set(devices[PAIR].itertuples(index=False, name=None))
    results = []
    # One request per card in each wave. No payment can see its own push.
    for _, wave in today.groupby(today.groupby('card_id').cumcount()):
        request = wave[PAIR + ['amount_vnd', 'channel', 'currency', 'auth_method', 'auth_ts']]
        request = request.rename(columns={'auth_ts': 'request_ts'})
        online = store.get_online_features(features=service, entity_rows=request.to_dict('records')).to_df()
        expected = stats.reindex(wave.card_id).reset_index(drop=True)
        expected['amount'] = wave.amount_vnd.to_numpy()
        expected['amount_to_avg_ratio'] = expected.amount / expected.avg_amount_90d
        expected['days_since_card_issue'] = (wave.auth_ts - wave.card_id.map(issued)).dt.total_seconds().to_numpy() / 86400
        expected['days_since_last_active'] = (wave.auth_ts.to_numpy() - expected.stats_ts).dt.total_seconds() / 86400
        expected['is_ecom'] = wave.channel.eq('ecom').to_numpy(dtype=int)
        expected['is_foreign'] = wave.currency.ne('VND').to_numpy(dtype=int)
        expected['is_otp'] = wave.auth_method.eq('3ds_otp').to_numpy(dtype=int)
        expected['is_night'] = wave.auth_ts.dt.hour.lt(6).to_numpy(dtype=int)
        new, pushed = [], []
        for i, row in enumerate(wave.itertuples()):
            old = previous.get(row.card_id)
            for field in ['auth_count_10m', 'amount_sum_1h', 'distinct_merchants_1h', 'distinct_units_1h']:
                window = timedelta(minutes=10 if field == 'auth_count_10m' else 60)
                fresh = old and row.auth_ts - old['rt_ts'] <= window
                expected.at[i, field + '_now'] = old[field] if fresh else 0
            pair = (row.card_id, row.device_id)
            first = row.channel == 'ecom' and pair not in seen
            expected.at[i, 'is_new_device'] = int(first)
            if first:
                seen.add(pair)
                new.append(dict(card_id=row.card_id, device_id=row.device_id, event_timestamp=row.auth_ts,
                                first_seen_ts=row.auth_ts))
            previous[row.card_id] = updates[row.auth_id]
            pushed.append(updates[row.auth_id])
        np.testing.assert_allclose(online[features].to_numpy(dtype=float), expected[features].to_numpy(dtype=float),
                                   rtol=1e-10, atol=1e-8, equal_nan=True)
        results.append(online[features].assign(auth_id=wave.auth_id.to_numpy()))
        store.push('card_auth_rt_push', pd.DataFrame(pushed))
        if new:
            store.push('card_device_push', pd.DataFrame(new))
    return pd.concat(results, ignore_index=True)


if __name__ == '__main__':
    cache = redis.Redis(host='127.0.0.1', socket_timeout=5)
    assert cache.dbsize() == 0
    frames, today, updates = inputs()
    store = materialize(frames)
    result = lookup(store, frames, today, updates)
    assert result.auth_id.nunique() == len(today) and cache.dbsize() > 0
    tmp = Path('/results/pending.parquet')
    result.to_parquet(tmp, index=False)
    tmp.replace(f'/results/{DAY.date()}.parquet')
    print(json.dumps(dict(feast=feast.__version__, service='fraud_model_v1', replay=os.environ['REPLAY_JOB'],
                          day=REPLAY['day'], materialized={v.name: len(df) for v, df in zip(VIEWS, frames)},
                          redis_version=cache.info('server')['redis_version'], redis_keys=cache.dbsize(),
                          requests=len(result), features=len(result.columns)-1, new_devices=int(result.is_new_device.sum()),
                          fresh_hour=int((result.amount_sum_1h_now > 0).sum()),
                          max_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)))
