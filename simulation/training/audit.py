"""Temporal-leakage audit: recompute features from raw history with plain date filters, knowing only what existed
strictly before each payment, and compare with what the Feast point-in-time join served.

Independent of Feast and of the DP3 Delta table, so a join that peeks past the payment (or an offline table that
counts same-day activity) shows up as a mismatch. Run on a seeded sample plus whole-frame invariants.
"""
import numpy as np
import pandas as pd

from history import SERVING_LAG, read

DAY = pd.Timedelta(days=1)
WINDOWS = (('auth_count_10m', pd.Timedelta(minutes=10)), ('amount_sum_1h', pd.Timedelta(hours=1)),
           ('distinct_merchants_1h', pd.Timedelta(hours=1)), ('distinct_units_1h', pd.Timedelta(hours=1)))
STATS = ['txn_count_30d', 'distinct_merchants_30d', 'avg_amount_90d', 'std_amount_90d', 'ecom_ratio_90d',
         'foreign_txn_ratio_90d', 'dispute_count_180d']


def _same(a, b) -> bool:
    if pd.isna(a) or pd.isna(b):
        return bool(pd.isna(a) and pd.isna(b))
    return bool(np.isclose(a, b, rtol=1e-6, atol=1e-6))


class Raw:
    """Settled payments, disputes and authorizations grouped by card."""

    def __init__(self, auth: pd.DataFrame, names: dict[str, str]):
        fact = read('core-banking-export/transactions',
                    'transaction_id txn_ts card_id merchant_id amount_vnd channel currency status created_ts')
        fact = fact.sort_values('created_ts').drop_duplicates('transaction_id')
        fact = fact[fact.status == 'settled']
        disputes = read('core_banking/disputes.parquet', 'transaction_id reported_ts')
        disputes = disputes.merge(fact[['transaction_id', 'card_id']])
        self.fact = {card: g.reset_index(drop=True) for card, g in fact.groupby('card_id')}
        self.disputes = {card: g.reported_ts.reset_index(drop=True) for card, g in disputes.groupby('card_id')}
        auth = auth.assign(unit=auth.geo_city.map(names))
        self.auth = {card: g.reset_index(drop=True) for card, g in auth.groupby('card_id')}


def _stats(raw: Raw, card: str, ts: pd.Timestamp) -> dict | None:
    cutoff = ts - SERVING_LAG
    txn = raw.fact.get(card)
    reports = raw.disputes.get(card, pd.Series(dtype='datetime64[ns]'))
    days = pd.concat([txn.txn_ts.dt.floor('D') if txn is not None else pd.Series(dtype='datetime64[ns]'),
                      reports.dt.floor('D')])
    days = days[days + DAY <= cutoff]
    if days.empty:
        return None
    event = days.max() + DAY
    quarter = txn[(txn.txn_ts >= event - 90 * DAY) & (txn.txn_ts < event)] if txn is not None else None
    month = quarter[quarter.txn_ts >= event - 30 * DAY] if quarter is not None else None
    n = 0 if quarter is None else len(quarter)
    return {
        'stats_ts': event,
        'txn_count_30d': 0 if month is None else len(month),
        'distinct_merchants_30d': 0 if month is None else month.merchant_id.nunique(),
        'avg_amount_90d': quarter.amount_vnd.mean() if n else np.nan,
        'std_amount_90d': quarter.amount_vnd.std(ddof=0) if n else np.nan,
        'ecom_ratio_90d': quarter.channel.eq('ecom').mean() if n else np.nan,
        'foreign_txn_ratio_90d': quarter.currency.ne('VND').mean() if n else np.nan,
        'dispute_count_180d': int(((reports >= event - 180 * DAY) & (reports < event)).sum()),
    }


def _realtime(raw: Raw, card: str, ts: pd.Timestamp) -> dict:
    history = raw.auth.get(card)
    earlier = history[history.auth_ts <= ts - SERVING_LAG]
    if earlier.empty:
        return {name: 0 for name, _ in WINDOWS}
    last = earlier.iloc[-1]
    upto = history.iloc[:earlier.index[-1] + 1]
    age = ts - last.auth_ts
    hour = upto[upto.auth_ts >= last.auth_ts - pd.Timedelta(hours=1)]
    value = {
        'auth_count_10m': int((upto.auth_ts >= last.auth_ts - pd.Timedelta(minutes=10)).sum()),
        'amount_sum_1h': int(hour.amount_vnd.sum()),
        'distinct_merchants_1h': hour.merchant_id.nunique(),
        'distinct_units_1h': hour.unit.nunique(),
    }
    return {name: value[name] if age <= window else 0 for name, window in WINDOWS}


def _new_device(raw: Raw, row) -> int:
    if row.channel != 'ecom':
        return 0
    history = raw.auth[row.card_id]
    seen = history[(history.device_id == row.device_id) & (history.auth_ts <= row.request_ts - SERVING_LAG)]
    return int(seen.empty)


def audit(frame: pd.DataFrame, raw: Raw, features: list[str], profile: pd.DataFrame,
          sample: int = 500, seed: int = 7, focus: pd.Series | None = None) -> dict:
    """`frame`: one row per payment with request fields and the 20 served features.

    `focus` marks payments that are always recomputed (the labelled frauds), on top of the random sample."""
    bad: dict[str, int] = {}
    examples: list[dict] = []

    def flag(name: str, row, got, want) -> None:
        bad[name] = bad.get(name, 0) + 1
        if len(examples) < 5:
            examples.append({'feature': name, 'transaction_id': row.transaction_id, 'served': str(got), 'expected': str(want)})

    # Whole-frame invariants that need no recomputation.
    issued = frame.card_id.map(profile.set_index('card_id').card_issue_ts)
    request = {
        'amount': frame.amount_vnd.astype(float), 'is_ecom': frame.channel.eq('ecom'),
        'is_foreign': frame.currency.ne('VND'), 'is_otp': frame.auth_method.eq('3ds_otp'),
        'is_night': frame.request_ts.dt.hour.lt(6),
        'days_since_card_issue': (frame.request_ts - issued).dt.total_seconds() / 86400,
    }
    for name, want in request.items():
        diff = ~np.isclose(frame[name].astype(float), want.astype(float), rtol=1e-9, atol=1e-9, equal_nan=True)
        if diff.any():
            bad[name] = int(diff.sum())
    if (frame.days_since_card_issue < 0).any():
        bad['card_used_before_issue'] = int((frame.days_since_card_issue < 0).sum())
    if (frame.days_since_last_active <= 0).any():
        bad['stats_not_strictly_before_payment'] = int((frame.days_since_last_active <= 0).sum())
    ratio = frame.amount_vnd / frame.avg_amount_90d.where(frame.avg_amount_90d > 0)
    if not np.isclose(frame.amount_to_avg_ratio, ratio, rtol=1e-9, equal_nan=True).all():
        bad['amount_to_avg_ratio'] = 1

    picked = frame.sample(min(sample, len(frame)), random_state=seed)
    if focus is not None:
        picked = pd.concat([picked, frame[focus.to_numpy()]]).drop_duplicates('transaction_id')
    for row in picked.itertuples():
        ts = row.request_ts
        stats = _stats(raw, row.card_id, ts)
        if stats is None:
            for name in STATS + ['days_since_last_active']:
                if not pd.isna(getattr(row, name)):
                    flag(name, row, getattr(row, name), None)
        else:
            for name in STATS:
                if not _same(getattr(row, name), stats[name]):
                    flag(name, row, getattr(row, name), stats[name])
            if not _same(row.days_since_last_active, (ts - stats['stats_ts']) / DAY):
                flag('days_since_last_active', row, row.days_since_last_active, (ts - stats['stats_ts']) / DAY)
        for name, want in _realtime(raw, row.card_id, ts).items():
            if not _same(getattr(row, name + '_now'), want):
                flag(name + '_now', row, getattr(row, name + '_now'), want)
        want = _new_device(raw, row)
        if row.is_new_device != want:
            flag('is_new_device', row, row.is_new_device, want)
    return {'features': len(features), 'rows': len(frame), 'sampled': len(picked), 'mismatches': bad,
            'examples': examples, 'passed': not bad}
