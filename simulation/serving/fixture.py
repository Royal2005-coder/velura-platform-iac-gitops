"""Extract a consistent five-input validation sample without customer identifiers."""

import hashlib
import json
import sys
from pathlib import Path

from bridge import QUERY, check, project, sql

out = Path(sys.argv[1])
row = json.loads(sql(QUERY + " limit 1")[0])
item = project(row)
job = item["job"]
version = item["model_digest"]
payload = bytes.fromhex(
    sql(f"select encode(payload,'hex') from models where version='{version}'")[0]
)
check(hashlib.sha256(payload).hexdigest() == version, "artifact")
(out / "model.ubj").write_bytes(payload)
(out / "metadata.json").write_text(
    json.dumps({"version": version, "t_low": item["t_low"], "t_high": item["t_high"]})
)
rows = [
    json.loads(s)
    for s in sql(f"""select json_build_array(auth_id, amount_vnd, (channel='ecom')::int, (channel='atm')::int,
(currency!='VND')::int,(extract(hour from auth_ts)<6)::int,score,decision) from decisions where job='{job}' and version='{version}' order by auth_id""")
]
check(
    len(rows) == len({r[0] for r in rows}) == item["authorizations"]
    and all(None not in r for r in rows),
    "fixture",
)
(out / "fixture.json").write_text(json.dumps([r[1:] for r in rows]))
print("snapshot", job, len(rows), version)
