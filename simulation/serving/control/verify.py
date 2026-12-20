"""Compare the scoped KServe predictor with 450 recorded synthetic authorizations."""
import json
import sys
from pathlib import Path
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import QUERY, check, project, sql

latest = project(json.loads(sql(QUERY + ' limit 1')[0]))
version = latest['model_digest']
rows = [json.loads(line) for line in sql(f"""
select json_build_array(amount_vnd, (channel='ecom')::int, (channel='atm')::int,
 (currency!='VND')::int, (extract(hour from auth_ts)<6)::int, score, decision)
from decisions where version='{version}' order by job desc, auth_id limit 450
""")]
check(len(rows) == 450, 'insufficient journal sample')
keys = ['amount_vnd', 'is_ecom', 'is_atm', 'is_foreign', 'is_night']
payload = {'instances': [dict(zip(keys, row[:5], strict=True)) for row in rows]}
request = Request('http://127.0.0.1:18808/v1/models/card-fraud:predict',
                  json.dumps(payload).encode(), {'Content-Type': 'application/json'})
with urlopen(request, timeout=20) as response:
    data = json.load(response)
check(data['model_version'] == version, 'version mismatch')
check(all(data[k] == latest[k] for k in ('t_low', 't_high')), 'thresholds differ')
errors = []
for row, score in zip(rows, data['predictions'], strict=True):
    decision = ('decline' if score >= data['t_high'] else
                'step_up' if score >= data['t_low'] else 'approve')
    check(decision == row[-1] and abs(row[-2]-score) <= 1e-6, 'decision or score mismatch')
    errors.append(abs(row[-2]-score))
print(json.dumps({'rows': len(rows), 'max_error': max(errors), 'version': version}))
