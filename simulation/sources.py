"""Generate the upstream replay corpus once and reconcile the card and app feeds."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import pandas as pd
import pyarrow.parquet as pq
import yaml


GENERATOR = Path('/app/generator')
START, END = '2026-01-01', '2026-10-15'
VOLUME = dict(n_transactions=120_000, n_sessions=30_000, n_customers=2_500, n_merchants=400)
SHARED = ['card_id', 'merchant_id', 'amount_vnd', 'channel']


def _read(path, columns=None):
    # Ignore Hive directory keys: late arrivals can cross the partition boundary.
    return pq.read_table(path, columns=columns, partitioning=None, use_threads=False).to_pandas()


def _generate(work):
    config = yaml.safe_load((GENERATOR / 'config.yaml').read_text())
    out = work / 'source'
    config.update(seed=42, period=dict(start=START, end=END), volume=VOLUME, output_dir=str(out))
    profile = work / 'config.yaml'
    # Mapping order matters to the generator's seeded random choices.
    profile.write_text(yaml.safe_dump(config, sort_keys=False))
    subprocess.run([sys.executable, str(GENERATOR / 'generate.py'), '--config', str(profile)],
                   check=True, stdout=sys.stderr)

    # A separate delivery, not a mutation of a real payment or a network retry.
    day = out / 'stream' / 'card_authorizations' / f'auth_date={START}'
    bad = _read(day / 'part-0.parquet').iloc[:1].copy()
    bad['auth_id'] = 'auth_ffffffffffff'
    bad['amount_vnd'] = -1
    bad.to_parquet(day / 'invalid.parquet', index=False)
    return out


def _first(rows, key, arrival):
    duplicates = rows[rows.duplicated(key, keep=False)]
    payloads = duplicates.drop(columns=arrival).drop_duplicates()
    if payloads[key].duplicated().any():
        raise ValueError(f'Conflicting deliveries for the same {key}')
    return rows.sort_values(arrival, kind='stable').drop_duplicates(key, ignore_index=True)


def _core(core, name, key, pattern, columns):
    rows = _read(core / f'{name}.parquet', [key, *columns])
    if rows.isna().any().any() or not rows[key].str.fullmatch(pattern).all():
        raise ValueError(f'Invalid core {name} records')
    return rows.set_index(key, verify_integrity=True)


def _transactions(source, metrics, publish):
    auth = _read(source / 'stream' / 'card_authorizations',
                 ['auth_id', *SHARED, 'auth_ts', 'received_ts'])
    metrics['authorizations'] = len(auth)
    invalid = auth.amount_vnd.isna() | auth.amount_vnd.le(0)
    metrics['invalid_quarantined'] = int(invalid.sum())
    if publish:
        quarantine = source / 'quarantine'
        quarantine.mkdir()
        auth.loc[invalid].assign(reason='invalid_amount_vnd').to_parquet(
            quarantine / 'invalid_authorizations.parquet', index=False)
    auth = auth.loc[~invalid]
    if (auth.isna().any().any() or not auth.auth_id.str.fullmatch(r'auth_[0-9a-f]{12}').all()
            or not auth.channel.isin(['ecom', 'pos', 'atm']).all()
            or not auth.auth_ts.between(START, pd.Timestamp(END) + pd.Timedelta(days=1), inclusive='left').all()
            or (auth.received_ts < auth.auth_ts).any()):
        raise ValueError('Invalid card authorization')
    tx = _first(auth, 'auth_id', 'received_ts')
    metrics['retries'] = len(auth) - len(tx)
    metrics['transactions'] = len(tx)
    metrics['late_over_5m'] = int(((tx.received_ts - tx.auth_ts) > pd.Timedelta(minutes=5)).sum())
    del auth

    exports = _read(source / 'core-banking-export' / 'transactions',
                    ['transaction_id', *SHARED, 'txn_ts', 'currency', 'created_ts'])
    metrics['exports'] = len(exports)
    settled = _first(exports, 'transaction_id', 'created_ts').set_index('transaction_id')
    metrics['duplicate_exports'] = len(exports) - len(settled)
    del exports
    ids = tx.auth_id.str.replace('auth_', 'txn_', regex=False)
    if len(settled) != len(tx) or not ids.isin(settled.index).all():
        raise ValueError('Unmatched authorization or settlement IDs')
    settled = settled.loc[ids].reset_index(drop=True)
    if not settled.txn_ts.equals(tx.auth_ts) or any(not settled[c].equals(tx[c]) for c in SHARED):
        raise ValueError('Settlement details differ from authorization')
    tx['currency'] = settled.currency
    del settled

    core = source / 'core_banking'
    merchants = _core(core, 'merchants', 'merchant_id', r'mer_[0-9a-f]{8}', ['country'])
    currency = merchants.country.eq('VN').map({True: 'VND', False: 'USD'})
    if not tx.merchant_id.map(currency).equals(tx.currency):
        raise ValueError('Unknown merchant or incorrect settlement currency')
    cards = _core(core, 'cards', 'card_id', r'card_[0-9a-f]{8}', ['account_id', 'issue_ts'])
    accounts = _core(core, 'accounts', 'account_id', r'acc_[0-9a-f]{8}', ['customer_id'])
    customers = _read(core / 'customers.parquet', ['customer_id']).customer_id.drop_duplicates()
    if (len(customers) != VOLUME['n_customers'] or not customers.str.fullmatch(r'cust_[0-9a-f]{8}', na=False).all()
            or not accounts.customer_id.isin(customers).all() or not cards.account_id.isin(accounts.index).all()
            or not (tx.card_id.map(cards.issue_ts) <= tx.auth_ts).all()):
        raise ValueError('Invalid customer, account or issued card relationship')
    tx['customer_id'] = tx.card_id.map(cards.account_id.map(accounts.customer_id))

    disputes = _core(core, 'disputes', 'transaction_id', r'txn_[0-9a-f]{12}',
                     ['reported_ts', 'is_confirmed_fraud'])
    if not disputes.index.isin(ids).all():
        raise ValueError('Dispute without a settlement')
    tx['reported_ts'] = ids.map(disputes.reported_ts)
    if (tx.reported_ts < tx.auth_ts).any():
        raise ValueError('Dispute precedes payment')
    tx['is_confirmed_fraud'] = ids.isin(disputes.index[disputes.is_confirmed_fraud])
    metrics['disputes'] = len(disputes)
    metrics['confirmed_fraud'] = int(tx.is_confirmed_fraud.sum())
    tx.sort_values(['auth_ts', 'auth_id'], ignore_index=True, inplace=True)
    return tx, customers


def _load(source, publish=False):
    metrics = {}
    tx, customers = _transactions(source, metrics, publish)
    events = _read(source / 'stream' / 'app_events')
    if (events.event_id.duplicated().any() or not events.event_id.str.fullmatch(r'evt_[0-9a-f]{12}', na=False).all()
            or not events.session_id.str.fullmatch(r'ses_[0-9a-f]{10}', na=False).all()
            or not events.customer_id.isin(customers).all()
            or not (events.received_ts >= events.event_ts).all()):
        raise ValueError('Invalid app event')
    sessions = events.groupby('session_id').customer_id.nunique()
    truth = _read(source / '_truth' / 'ato_sessions.parquet', ['session_id'])
    if (sessions != 1).any() or truth.session_id.duplicated().any() or not truth.session_id.isin(sessions.index).all():
        raise ValueError('Invalid app session relationship')
    metrics.update(app_events=len(events), sessions=len(sessions), ato_sessions=len(truth))
    events.sort_values(['event_ts', 'event_id'], ignore_index=True, inplace=True)
    return tx, events, metrics


def load(root: Path) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, int]]:
    """Publish only after all feeds, including the quarantine, validate together."""
    root = root.resolve()
    source = root / 'source'
    if source.is_dir():
        return _load(source)
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as staging:
        generated = _generate(Path(staging))
        result = _load(generated, publish=True)
        generated.rename(source)
        return result
