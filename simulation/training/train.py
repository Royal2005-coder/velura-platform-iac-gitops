"""Shadow candidate on the upstream 20-feature service fraud_model_v1, compared with the live champion.

Every feature is a Feast point-in-time value (history.py); every label is final (model.py's 60-day maturity rule).
Nothing here touches the live model: the report always says promoted=false, and `promotable` only says whether
every gate would allow a human to start a promotion.

  train  [START, TRAIN_END)             labels as of VALID_FROM   (the champion's own window and label date)
  gap    60 days                        train labels become final before the model is used
  valid  [VALID_FROM, REPLAY_FROM)      thresholds (champion: score quantiles; upstream: FPR budgets on labels)
  test   [REPLAY_FROM, label_as_of-60d) labels as of label_as_of; the newest authorizations are still immature
"""
import base64
import json
import resource
import time
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb
from fraud_ml import profile
from fraud_ml.evaluate import ModelEvaluator
from sklearn.metrics import average_precision_score, roc_auc_score

import audit
import history
import model
import sources

CHAMPION = Path('/app/champion').read_text().strip()
MIN_FRAUDS = {'train': 30, 'valid': 20, 'test': 30}
# Upstream validation.py allows history features to be NULL before a card's first active day, nothing else.
MAX_NULL = {'txn_count_30d': 0.3, 'distinct_merchants_30d': 0.3, 'avg_amount_90d': 0.3, 'std_amount_90d': 0.3,
            'ecom_ratio_90d': 0.3, 'foreign_txn_ratio_90d': 0.3, 'dispute_count_180d': 0.3,
            'days_since_last_active': 0.3, 'amount_to_avg_ratio': 0.3}
LEAK_AUC = 0.98
BOOTSTRAPS = 500
LEAK_SHIFT = timedelta(days=3)
PARAMS = {'objective': 'binary:logistic', 'tree_method': 'hist', 'device': 'cpu', 'nthread': 2, 'seed': 42,
          'max_depth': 3, 'eta': 0.08, 'min_child_weight': 5}
ROUNDS = 80
STARTED = time.monotonic()


def step(name: str) -> None:
    print(json.dumps({'step': name, 's': round(time.monotonic() - STARTED, 1),
                      'rss_mib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}), flush=True)


def served(fs, rows: pd.DataFrame, chunk: int = 5_000) -> pd.DataFrame:
    """Feast point-in-time features of `rows`, in chunks to bound memory."""
    return pd.concat([history.point_in_time(fs, rows.iloc[i:i + chunk]) for i in range(0, len(rows), chunk)],
                     ignore_index=True)


def labels(rows: pd.DataFrame, as_of: pd.Timestamp) -> np.ndarray:
    return model._labels(rows, as_of).to_numpy(dtype=int)


def fit(x: pd.DataFrame, y: np.ndarray) -> xgb.Booster:
    if len(set(y)) != 2:
        raise ValueError('training needs both mature fraud and legitimate examples')
    return xgb.train(PARAMS, xgb.DMatrix(x, label=y, nthread=2), num_boost_round=ROUNDS)


def predict(booster: xgb.Booster, x: pd.DataFrame) -> np.ndarray:
    return booster.inplace_predict(x.to_numpy(dtype='float32'), missing=np.nan)


def bytes_of(booster: xgb.Booster, valid_scores: np.ndarray) -> bytes:
    low, high = map(float, np.quantile(valid_scores, [0.99, 0.999]))
    booster.set_attr(t_low=str(low), t_high=str(high))
    return bytes(booster.save_raw(raw_format='ubj'))


def champion_check(train: pd.DataFrame, valid: pd.DataFrame) -> dict:
    """Refit the replay's champion with its own code; its bytes must hash to the version the replay serves."""
    champion = model._fit(train, model.VALID_FROM)
    scores = model._scored(champion, valid).score
    version = sha256(bytes_of(champion, scores.to_numpy())).hexdigest()
    return {'booster': champion, 'version': version, 'live_version': CHAMPION, 'reproduces_live': version == CHAMPION}


def champion_scores(champion: xgb.Booster, rows: pd.DataFrame) -> np.ndarray:
    return model._scored(champion, rows).score.to_numpy()


def lift_ci(y: np.ndarray, new: np.ndarray, old: np.ndarray) -> dict:
    """Paired bootstrap of the PR-AUC gain over the same test payments."""
    rng = np.random.default_rng(42)
    gains = []
    while len(gains) < BOOTSTRAPS:
        pick = rng.integers(0, len(y), len(y))
        if y[pick].sum() == 0:
            continue
        gains.append(average_precision_score(y[pick], new[pick]) - average_precision_score(y[pick], old[pick]))
    low, mid, high = np.quantile(gains, [0.05, 0.5, 0.95])
    return {'resamples': BOOTSTRAPS, 'gain_p05': float(low), 'gain_p50': float(mid), 'gain_p95': float(high)}


def single_feature_auc(x: pd.DataFrame, y: np.ndarray) -> dict[str, float]:
    out = {}
    for name in x.columns:
        value = x[name].fillna(-1e18).to_numpy()
        auc = roc_auc_score(y, value)
        out[name] = round(float(max(auc, 1 - auc)), 4)
    return out


def importance(booster: xgb.Booster) -> dict[str, float]:
    gain = booster.get_score(importance_type='total_gain')
    total = sum(gain.values()) or 1.0
    return {k: round(v / total, 4) for k, v in sorted(gain.items(), key=lambda kv: -kv[1])}


def main() -> None:
    tx, _, load_metrics = sources.load(Path('/data/corpus'))
    batch = history.report()
    label_as_of = pd.Timestamp(batch['labelAsOf'])
    # build_labels --as-of D sees disputes reported through the end of day D.
    label_known = label_as_of + pd.Timedelta(days=1)
    mature_end = label_as_of - model.MATURITY
    ts = tx.auth_ts
    known = int((tx.is_confirmed_fraud & tx.reported_ts.lt(label_known)).sum())
    step('corpus')

    auth = history.authorizations()
    frames = history.sources(auth)
    fs = history.store(frames)
    names = history.feature_names(fs)
    profile_frame = frames[1]
    step('feast_registry')

    windows = {'train': (model.START, model.TRAIN_END), 'valid': (model.VALID_FROM, model.REPLAY_FROM),
               'test': (model.REPLAY_FROM, mature_end)}
    split = {n: tx[(ts >= lo) & (ts < hi)] for n, (lo, hi) in windows.items()}
    as_of = {'train': model.VALID_FROM, 'valid': label_known, 'test': label_known}
    y = {n: labels(rows, as_of[n]) for n, rows in split.items()}
    counts = {n: {'rows': len(split[n]), 'frauds': int(y[n].sum())} for n in split}
    ent = history.entities(pd.concat(split.values()), auth)
    step('labels')

    pit = served(fs, ent)
    meta = ent[['transaction_id', 'auth_id']].merge(pit[['transaction_id', *names]], on='transaction_id', validate='one_to_one')
    x = {n: meta.set_index('auth_id').loc[rows.auth_id, names].reset_index(drop=True).astype('float32')
         for n, rows in split.items()}
    step('point_in_time')

    raw = audit.Raw(auth, history.units())
    fraud_ids = set(pd.concat(split.values()).auth_id[np.concatenate(list(y.values())) == 1])
    leak = audit.audit(pit, raw, names, profile_frame, focus=pit.transaction_id.isin({i.replace('auth_', 'txn_') for i in fraud_ids}))
    control_rows = ent[ent.auth_id.isin(split['test'].auth_id.sample(2000, random_state=3))]
    leaked = history.point_in_time(fs, control_rows, shift=LEAK_SHIFT)
    control = audit.audit(leaked, raw, names, profile_frame, sample=300)
    step('audit')

    champion = champion_check(split['train'], split['valid'])
    cand = fit(x['train'], y['train'])
    cand_valid = predict(cand, x['valid'])
    cand_bytes = bytes_of(cand, cand_valid)
    version = sha256(cand_bytes).hexdigest()
    score = {'candidate': {n: predict(cand, x[n]) for n in ('valid', 'test')},
             'champion': {n: champion_scores(champion['booster'], split[n]) for n in ('valid', 'test')}}
    evaluator = ModelEvaluator()
    result = {}
    for arm, s in score.items():
        t = evaluator.thresholds(y['valid'], s['valid'])
        result[arm] = evaluator.metrics(y['test'], s['test'], t) | t
    gain = lift_ci(y['test'], score['candidate']['test'], score['champion']['test'])
    drift = profile.psi_against(profile.build(x['valid'], model_version=version), x['test'])
    nulls = {n: round(float(x['train'][n].isna().mean()), 4) for n in names}
    nulls_ok = all(frame[n].isna().mean() <= MAX_NULL.get(n, 0.0) for frame in x.values() for n in names)
    solo = single_feature_auc(x['train'], y['train'])
    step('fit')

    gates = {
        'upstream_contract': len(names) == 20 and len(set(names)) == 20,
        'labels_match_batch_report': known == batch['positives'],
        'train_labels_mature': windows['train'][1] + model.MATURITY <= as_of['train'],
        'embargo_before_validation': windows['train'][1] + model.MATURITY <= windows['valid'][0],
        'eval_labels_mature': windows['test'][1] + model.MATURITY <= label_as_of and windows['valid'][1] <= windows['test'][1],
        'splits_ordered': windows['train'][1] <= windows['valid'][0] and windows['valid'][1] <= windows['test'][0],
        'enough_frauds': all(counts[n]['frauds'] >= MIN_FRAUDS[n] for n in counts),
        'no_feature_leakage': leak['passed'],
        'leak_control_detected': not control['passed'],
        'nulls_within_limits': nulls_ok,
        'no_label_proxy_feature': max(solo.values()) < LEAK_AUC,
        'inputs_stable': all(v <= model.PSI_LIMIT for v in drift.values()),
        'baseline_is_live_champion': champion['reproduces_live'],
        'upstream_promotion_rule': evaluator.passed(result['candidate'], result['champion']),
        'gain_confident': gain['gain_p05'] > 0,
    }
    report = {
        'features': names, 'feature_service': 'fraud_model_v1', 'windows': {n: [str(lo.date()), str(hi.date())] for n, (lo, hi) in windows.items()},
        'label_as_of': str(label_as_of.date()), 'train_label_as_of': str(model.VALID_FROM.date()),
        'counts': counts, 'corpus': load_metrics, 'batch_report_positives': batch['positives'],
        'point_in_time_rows': len(pit), 'leakage_audit': leak, 'leakage_control': {k: control[k] for k in ('sampled', 'passed', 'mismatches')},
        'null_share_train': nulls, 'single_feature_auc': solo, 'gain_importance': importance(cand),
        'champion': {k: champion[k] for k in ('version', 'live_version', 'reproduces_live')},
        'metrics': result, 'pr_auc_gain': result['candidate']['pr_auc'] - result['champion']['pr_auc'], 'gain_ci': gain,
        'input_psi_valid_to_test': {k: round(v, 4) for k, v in drift.items()},
        'gates': gates, 'promotable': all(gates.values()), 'blocked_by': [g for g, ok in gates.items() if not ok],
        'candidate': {'sha256': version, 'status': 'shadow_only'}, 'promoted': False,
        'max_rss_mib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024, 'seconds': round(time.monotonic() - STARTED, 1),
    }
    print(json.dumps({'report': report, 'ubj': base64.b64encode(cand_bytes).decode()}, default=lambda o: o.item()))


main()
