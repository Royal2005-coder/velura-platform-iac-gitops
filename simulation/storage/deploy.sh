#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl -n velura-sim "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
bash bootstrap.sh
# Do not copy, print, or persist credentials outside the namespace.
secret=$(k get secret bankops-seaweed --ignore-not-found -o name)
if [[ -z $secret ]]; then
  python3 - <<'PY' | k create -f -
import json, secrets
identity = dict(name='bankops', actions=[f'{action}:bankops-delta' for action in ('Admin','List','Read','Write')],
                credentials=[dict(accessKey=secrets.token_hex(10), secretKey=secrets.token_hex(24))])
print(json.dumps(dict(apiVersion='v1', kind='Secret', immutable=True, metadata=dict(name='bankops-seaweed'),
                      stringData={'config.json': json.dumps(dict(identities=[identity]))})))
PY
fi
previous=$(k get deploy bankops-seaweed --ignore-not-found -o name)
rollback(){
  if [[ -z $previous ]]; then k scale deployment/bankops-seaweed --replicas=0; fi
}
trap rollback ERR
k apply -f storage.yaml
k rollout status deploy/bankops-seaweed --timeout=90s
bash run.sh
k apply -f cron.yaml
