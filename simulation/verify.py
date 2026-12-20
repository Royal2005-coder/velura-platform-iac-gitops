"""Run in an isolated manual replay Job, never against a production database."""
import json
from collections import Counter
from pathlib import Path

import pandas as pd
import psycopg

from model import score
from replay import START, alerts, run
from sources import load

report = run()
assert run() == report
assert report['model']['stress_alert'] and report['model']['pr_auc'] is None
assert report['model']['scored_rows'] == report['authorizations']
root = Path('/data/corpus')
tx, events, quality = load(root)
assert quality['transactions'] + quality['retries'] + quality['invalid_quarantined'] == quality['authorizations']
assert quality['exports'] == quality['transactions'] + quality['duplicate_exports']
assert len(pd.read_parquet(root/'source/quarantine/invalid_authorizations.parquet')) == 1
truth = pd.read_parquet(root/'source/_truth/ato_sessions.parquet')
hits = dict(alerts(events.sort_values('received_ts')))
confirmed = set(hits).intersection(truth.session_id)
assert confirmed and set(hits.values()) == {'new_device','split_transfer','blocked_after_reset'}
assert hits == dict(alerts(events))
_, mature, _ = score(tx, pd.Timestamp('2026-10-01'))
assert mature['pr_auc'] is not None and mature['model_version'] == report['model']['model_version']
shift = tx.auth_ts.between(START, START + pd.Timedelta(days=1), inclusive='left')
tx.loc[shift, 'amount_vnd'] *= 3
_, drift, _ = score(tx, START)
assert drift['retrain'] and drift['candidate']['status'] == 'shadow_only' and not drift['promoted']
with psycopg.connect() as db:
    counts = db.execute('select count(*), count(distinct (cycle, auth_id)) from decisions').fetchone()
    assert counts[0] == counts[1] and counts[0] >= report['authorizations']
print(json.dumps(dict(ato=Counter(hits.values()), confirmed=len(confirmed), total_truth=len(truth),
                      mature_pr_auc=mature['pr_auc'], mature_rows=mature['evaluation_rows'],
                      shifted=drift['candidate'], unique_decisions=counts[0])))
print(json.dumps(report))
