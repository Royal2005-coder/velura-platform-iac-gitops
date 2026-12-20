"""CPU fraud replay. Only the fixed champion supplies decisions and persisted model bytes."""
from hashlib import sha256

import numpy as np
import pandas as pd
import xgboost as xgb
from fraud_ml import profile
from sklearn.metrics import average_precision_score


START = pd.Timestamp('2026-01-01')
TRAIN_END = START + pd.Timedelta(days=100)
MATURITY = pd.Timedelta(days=60)
VALID_FROM = TRAIN_END + MATURITY
REPLAY_FROM = VALID_FROM + pd.Timedelta(days=30)
EVAL_WINDOW = pd.Timedelta(days=7)
MIN_ROWS = 100
PSI_LIMIT = 0.25
MAX_PR_DROP = 0.05
STRESS_FACTOR = 3.0


def _features(rows: pd.DataFrame) -> pd.DataFrame:
    # No dispute, arrival, identifier or future aggregate is a model input.
    return pd.DataFrame({
        'amount_vnd': rows.amount_vnd,
        'is_ecom': rows.channel.eq('ecom'),
        'is_atm': rows.channel.eq('atm'),
        'is_foreign': rows.currency.ne('VND'),
        'is_night': rows.auth_ts.dt.hour.lt(6),
    }, dtype='float32')


def _labels(rows: pd.DataFrame, as_of: pd.Timestamp) -> pd.Series:
    if rows.auth_ts.ge(as_of - MATURITY).any():
        raise ValueError('label window includes immature authorizations')
    return rows.reported_ts.lt(as_of) & rows.is_confirmed_fraud


def _fit(rows: pd.DataFrame, as_of: pd.Timestamp) -> xgb.Booster:
    rows = rows.sort_values(['auth_ts', 'auth_id'])
    labels = _labels(rows, as_of)
    if labels.nunique() != 2:
        raise ValueError('training needs both mature fraud and legitimate examples')
    data = xgb.DMatrix(_features(rows), label=labels, nthread=2)
    # Fixed rounds: validation labels are not available at the first replay day.
    return xgb.train({
        'objective': 'binary:logistic', 'tree_method': 'hist', 'device': 'cpu',
        'nthread': 2, 'seed': 42, 'max_depth': 3, 'eta': 0.08, 'min_child_weight': 5,
    }, data, num_boost_round=80)


def _scored(model: xgb.Booster, rows: pd.DataFrame, factor: float = 1.0) -> pd.DataFrame:
    features = _features(rows)
    if factor != 1.0:
        features['amount_vnd'] *= factor
    features['score'] = model.inplace_predict(features)
    return features


def _pr_auc(rows: pd.DataFrame, scores: pd.Series, day: pd.Timestamp) -> float | None:
    labels = _labels(rows, day)
    if labels.nunique() != 2:
        return None
    return float(average_precision_score(labels, scores))


def _psi(reference: dict, scored: pd.DataFrame) -> dict[str, float]:
    values = profile.psi_against(reference, scored)
    if values.keys() != set(scored.columns) or not all(np.isfinite(v) for v in values.values()):
        raise ValueError('missing or non-finite PSI')
    return {name: round(value, 8) for name, value in values.items()}


def score(tx: pd.DataFrame, day: pd.Timestamp) -> tuple[pd.DataFrame, dict, bytes]:
    """Score a complete event day, using only labels final before its opening midnight."""
    if day < REPLAY_FROM or day != day.normalize():
        raise ValueError(f'replay day must start at midnight on or after {REPLAY_FROM.date()}')
    ts = tx.auth_ts
    train = tx.loc[(ts >= START) & (ts < TRAIN_END)]
    valid = tx.loc[(ts >= VALID_FROM) & (ts < REPLAY_FROM)]
    live = tx.loc[(ts >= day) & (ts < day + pd.Timedelta(days=1))]
    if len(valid) < MIN_ROWS or live.empty:
        raise ValueError('insufficient reference data or missing replay day')

    champion = _fit(train, VALID_FROM)
    baseline = _scored(champion, valid)
    # Unlabelled validation quantiles target review volumes, not measured false-positive rates.
    low, high = map(float, np.quantile(baseline.score, [0.99, 0.999]))
    champion.set_attr(t_low=str(low), t_high=str(high))
    model_bytes = bytes(champion.save_raw(raw_format='ubj'))
    version = sha256(model_bytes).hexdigest()
    reference = profile.build(baseline, model_version=version)
    current = _scored(champion, live)
    decisions = live[['auth_id', 'card_id']].copy()
    decisions['score'] = current.score
    decisions['decision'] = np.select(
        [current.score >= high, current.score >= low], ['decline', 'step_up'], default='approve',
    )

    coverage = len(live) >= MIN_ROWS
    psi = _psi(reference, current) if coverage else {}
    # The counterfactual batch is rescored, never fed into training or the live gate.
    stress_psi = _psi(reference, _scored(champion, live, STRESS_FACTOR)) if coverage else {}
    psi_alert = any(v > PSI_LIMIT for v in psi.values())
    stress_alert = any(v > PSI_LIMIT for v in stress_psi.values())

    mature_end = day - MATURITY
    reference_auc = live_auc = drop = None
    evaluated = 0
    if mature_end >= REPLAY_FROM:
        reference_auc = _pr_auc(valid, baseline.score, day)
    if mature_end >= REPLAY_FROM + EVAL_WINDOW:
        recent = tx.loc[(ts >= mature_end - EVAL_WINDOW) & (ts < mature_end)]
        evaluated = len(recent)
        if evaluated >= MIN_ROWS:
            live_auc = _pr_auc(recent, _scored(champion, recent).score, day)
        if reference_auc is not None and live_auc is not None:
            drop = reference_auc - live_auc
    performance_alert = drop is not None and drop > MAX_PR_DROP
    retrain = psi_alert or performance_alert
    candidate = None
    if retrain:
        history = tx.loc[(ts >= START) & (ts < mature_end)]
        shadow = _fit(history, day)
        shadow_scores = _scored(shadow, live).score
        candidate = {
            'model_version': sha256(shadow.save_raw(raw_format='ubj')).hexdigest(),
            'train_rows': len(history), 'train_end_exclusive': mature_end.date().isoformat(),
            'shadow_rows': len(shadow_scores), 'mean_score': float(shadow_scores.mean()),
            'status': 'shadow_only',
        }

    metrics = {
        'model_version': version, 'train_rows': len(train), 'validation_rows': len(valid),
        'scored_rows': len(live), 't_low': low, 't_high': high,
        'psi': psi, 'psi_eligible': coverage, 'psi_alert': psi_alert,
        'stress_amount_factor': STRESS_FACTOR, 'stress_psi': stress_psi, 'stress_alert': stress_alert,
        'mature_end_exclusive': mature_end.date().isoformat(), 'evaluation_rows': evaluated,
        'validation_pr_auc': reference_auc, 'pr_auc': live_auc, 'pr_auc_drop': drop,
        'performance_alert': performance_alert, 'retrain': retrain, 'candidate': candidate,
        'promoted': False,
    }
    return decisions, metrics, model_bytes
