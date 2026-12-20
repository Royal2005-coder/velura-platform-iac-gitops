"""Point-in-time training frame: the pinned upstream Feast service fraud_model_v1 over the synthetic history.

Offline sources are the upstream batch outputs (DP3 stats, dim_card) and the same event-time realtime and device
rules as feast/materialize.py, applied to every authorization instead of one replay day. Feast's own point-in-time
join then serves each payment at event_timestamp = auth_ts - 1 ms, exactly what the online store holds when the
payment is scored: no payment sees its own push or anything written after it.
"""
import json
from collections import defaultdict, deque
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote

import feast
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytz

import fraud_features as upstream

CORPUS = Path('/data/corpus/source')
TABLES = Path('/tables/current')
VIEWS = (upstream.card_txn_stats_daily, upstream.card_profile, upstream.card_auth_realtime, upstream.card_device)
PAIR = ['card_id', 'device_id']
SERVING_LAG = timedelta(milliseconds=1)


def read(path: str, columns: str) -> pd.DataFrame:
    return pq.read_table(CORPUS / path, columns=columns.split(), partitioning=None, use_threads=False).to_pandas()


def report() -> dict:
    return json.loads((TABLES / 'report.json').read_text())


def delta(name: str) -> pd.DataFrame:
    """Active files of an upstream Delta table (add minus remove), reconciled with the batch phase's row count."""
    root = TABLES / name.replace('.', '/')
    log = root / '_delta_log'
    if any(log.glob('*.checkpoint.parquet')):
        raise ValueError(f'{name}: checkpointed Delta log is not supported')
    live: dict[str, None] = {}
    for commit in sorted(log.glob('*.json')):
        for line in commit.read_text().splitlines():
            action = json.loads(line)
            if 'add' in action:
                live[unquote(action['add']['path'])] = None
            elif 'remove' in action:
                live.pop(unquote(action['remove']['path']), None)
    frame = pd.concat([pq.read_table(root / path, partitioning=None, use_threads=False).to_pandas()
                       for path in live], ignore_index=True)
    if len(frame) != report()['tables'][name]:
        raise ValueError(f'{name}: {len(frame)} rows differ from the batch report')
    return frame


def authorizations() -> pd.DataFrame:
    """One row per authorization in event order, as feast/materialize.py reads them."""
    auth = read('stream/card_authorizations',
                'auth_id auth_ts received_ts card_id device_id merchant_id geo_city amount_vnd channel')
    auth = auth[auth.amount_vnd > 0].sort_values('received_ts', kind='stable').drop_duplicates('auth_id')
    return auth.sort_values(['auth_ts', 'auth_id'], ignore_index=True)


def units() -> dict[str, str]:
    mapping = read('core_banking/ref_province_mapping.parquet', 'old_province_name new_unit_name')
    names = dict(zip(mapping.old_province_name, mapping.new_unit_name))
    names.update({name: name for name in mapping.new_unit_name})
    return names


def realtime(auth: pd.DataFrame, names: dict[str, str]) -> pd.DataFrame:
    """card_auth_realtime rows: features over the card's authorizations up to and including each one."""
    windows = defaultdict(deque)
    minute10, hour = timedelta(minutes=10), timedelta(hours=1)
    rows = []
    for row in auth.itertuples():
        ts = row.auth_ts
        recent = windows[row.card_id]
        while recent and recent[0][0] < ts - hour:
            recent.popleft()
        recent.append((ts, row.amount_vnd, row.merchant_id, names[row.geo_city]))
        rows.append(dict(card_id=row.card_id, rt_ts=ts, event_timestamp=ts,
                         auth_count_10m=sum(r[0] >= ts - minute10 for r in recent),
                         amount_sum_1h=sum(r[1] for r in recent),
                         distinct_merchants_1h=len({r[2] for r in recent}),
                         distinct_units_1h=len({r[3] for r in recent})))
    return pd.DataFrame(rows)


def devices(auth: pd.DataFrame) -> pd.DataFrame:
    first = auth.dropna(subset=['device_id']).drop_duplicates(PAIR)[PAIR + ['auth_ts']]
    first = first.rename(columns={'auth_ts': 'first_seen_ts'})
    first['event_timestamp'] = first.first_seen_ts
    return first.reset_index(drop=True)


def sources(auth: pd.DataFrame) -> tuple[pd.DataFrame, ...]:
    """Frames in VIEWS order."""
    profile = delta('gold.dim_card').rename(columns={'issue_ts': 'card_issue_ts'})
    profile = profile[['card_id', 'card_type', 'network', 'card_issue_ts']]
    profile['event_timestamp'] = profile.card_issue_ts
    return delta('gold.feat_card_txn_stats_daily'), profile, realtime(auth, units()), devices(auth)


def _ns(frame: pd.DataFrame) -> pd.DataFrame:
    frame = frame.copy()
    for name in frame.columns[frame.dtypes.map(lambda t: str(t).startswith('datetime64'))]:
        frame[name] = frame[name].astype('datetime64[ns]')
    return frame


def _offline_source(view, frame: pd.DataFrame, path: str) -> None:
    """Keep Feast's left join intact even when every matching row is future or expired."""
    source = view.batch_source
    data = _ns(frame)
    for col in (source.timestamp_field, source.created_timestamp_column):
        if col:
            data[col] = data[col].dt.tz_localize(pytz.UTC)
    table = pa.Table.from_pandas(data, preserve_index=False)
    # Feast 0.66 Dask filters time *after* joining on keys. A null extension per
    # key survives that filter and sorts before every eligible observation. It
    # contributes no feature values. Keep Arrow types, including nullable ints.
    keys = PAIR if view is upstream.card_device else ['card_id']
    missing = data[keys].drop_duplicates()
    nulls = pa.Table.from_arrays([
        pa.array(missing[field.name], type=field.type) if field.name in keys else pa.nulls(len(missing), field.type)
        for field in table.schema
    ], schema=table.schema)
    pq.write_table(pa.concat_tables([table, nulls]), path)


def store(frames: tuple[pd.DataFrame, ...]) -> feast.FeatureStore:
    """Upstream views and service with file-backed sources: the registry holds the pinned definitions."""
    fs = feast.FeatureStore(repo_path='/app')
    objects = [upstream.card, upstream.device, upstream.auth_request]
    for view, frame in zip(VIEWS, frames, strict=True):
        source = view.batch_source
        path = f'/tmp/{source.name}.parquet'
        _offline_source(view, frame, path)
        view.batch_source = feast.FileSource(name=source.name, path=path, timestamp_field=source.timestamp_field,
                                             created_timestamp_column=source.created_timestamp_column)
        objects.append(view.batch_source)
        if view.stream_source:
            view.stream_source.batch_source = view.batch_source
            objects.append(view.stream_source)
        else:
            view.data_source = view.batch_source
    fs.apply([*objects, *VIEWS, upstream.fraud_request_features, upstream.fraud_model_v1])
    return fs


def feature_names(fs: feast.FeatureStore) -> list[str]:
    service = fs.get_feature_service('fraud_model_v1')
    names = [f.name for view in service.feature_view_projections for f in view.features]
    if len(set(names)) != len(names) or len(names) != 20:
        raise ValueError(f'fraud_model_v1 exposes {len(names)} features, expected 20')
    return names


def entities(tx: pd.DataFrame, auth: pd.DataFrame) -> pd.DataFrame:
    """Payments as the authorization switch sends them, keyed by transaction_id."""
    fact = read('core-banking-export/transactions', 'transaction_id auth_method created_ts')
    fact = fact.sort_values('created_ts').drop_duplicates('transaction_id')[['transaction_id', 'auth_method']]
    rows = tx.assign(transaction_id=tx.auth_id.str.replace('auth_', 'txn_', regex=False))
    rows = rows.merge(auth[['auth_id', 'device_id']], on='auth_id', how='left', validate='one_to_one')
    rows = rows.merge(fact, on='transaction_id', how='left', validate='one_to_one')
    if len(rows) != len(tx) or rows.auth_method.isna().any():
        raise ValueError('Payments without a unique authorization method')
    rows['device_id'] = rows.device_id.fillna(upstream.NO_DEVICE)
    rows['request_ts'] = rows.auth_ts
    rows['event_timestamp'] = rows.auth_ts - SERVING_LAG
    return rows


def point_in_time(fs: feast.FeatureStore, rows: pd.DataFrame, shift: timedelta = timedelta(0)) -> pd.DataFrame:
    """Feast historical features of every payment. `shift` moves the lookup time (a deliberate leak for the control)."""
    entity = _ns(rows[['transaction_id', *PAIR, 'amount_vnd', 'channel', 'currency', 'auth_method',
                       'request_ts', 'event_timestamp']])
    entity['event_timestamp'] = (entity.event_timestamp + shift).dt.tz_localize(pytz.UTC)
    service = fs.get_feature_service('fraud_model_v1')
    # Feast de-duplicates by join keys and timestamp, not by transaction ID.
    # Submit concurrent requests for the same card in separate lookups.
    occurrence = entity.groupby(['card_id', 'event_timestamp']).cumcount()
    result = pd.concat([fs.get_historical_features(entity_df=part, features=service).to_df()
                        for _, part in entity.groupby(occurrence)], ignore_index=True)
    if len(result) != len(rows) or result.transaction_id.duplicated().any():
        raise ValueError(f'Point-in-time join returned {result.transaction_id.nunique()} unique payments '
                         f'in {len(result)} rows; expected {len(rows)}')
    result = result.set_index('transaction_id').loc[rows.transaction_id].reset_index()
    if result.request_ts.dt.tz is not None:
        result['request_ts'] = result.request_ts.dt.tz_localize(None)
    return result
